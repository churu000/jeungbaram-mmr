# -*- coding: utf-8 -*-
"""
증바람 MMR 도우미  —  made by 츄르를 츄르룹
MMR 데이터 출처: 칼바람 분석기 (https://aram-mayhem.com)
- 롤 게임이 시작되면 같이 게임하는 10명의 증바람 MMR을 칼바람 분석기 사이트에서 자동 조회
- 직접 검색한 아이디는 자동 저장 -> 다음엔 누르기만 하면 조회
- 게임과 분리된 별도 창 (이동 / 최소화 / 항상 위 설정 가능)
"""
import json
import os
import re
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)                 # exe로 실행 중인지
RES_DIR = getattr(sys, "_MEIPASS", BASE)              # 화면/아이콘 파일 위치 (exe 안에 묶여 있음)
# 저장 데이터는 각자 PC의 AppData에 보관 -> 업데이트돼도 그대로 유지, 친구끼리 섞이지 않음
DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "JeungbaramMMR")
os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE = os.path.join(DATA_DIR, "saved_data.json")
LOG_FILE = os.path.join(DATA_DIR, "error.log")
# 예전 버전(폴더 안에 저장)에서 옮겨오기
_OLD_DATA = os.path.join(BASE, "saved_data.json")
if not os.path.exists(DATA_FILE) and os.path.exists(_OLD_DATA):
    try:
        import shutil
        shutil.copyfile(_OLD_DATA, DATA_FILE)
    except Exception:
        pass

# ---- 자동 업데이트 설정 ----
GITHUB_REPO = "churu000/jeungbaram-mmr"   # 새 버전을 받아올 깃허브 저장소
UPDATE_CHECK_HOURS = 6


def app_version():
    try:
        with open(os.path.join(RES_DIR, "_version.txt"), encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except Exception:
        return "dev"


APP_VERSION = app_version()
SITE_URL = "https://aram-mayhem.com/mmr/?category=broadcast&table=mmrLookup"
LIVE_URL = "https://127.0.0.1:2999/liveclientdata/"
POLL_SECONDS = 3


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def _excepthook(t, v, tb):
    log("".join(traceback.format_exception(t, v, tb)))


sys.excepthook = _excepthook
threading.excepthook = lambda a: log("".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))

try:
    import webview
except ImportError:
    log("pywebview 가 설치되지 않았습니다. '실행하기.bat' 으로 실행해 주세요.")
    raise


# ---------------------------------------------------------------- 공통 함수
def norm(name):
    """비교용: 띄어쓰기 제거 + 소문자"""
    return "".join(str(name).split()).lower()


def parse_names(text):
    """한 줄에 하나씩. 로비 채팅('xxx#tag 님이 로비에 참가하셨습니다.')도 인식"""
    names, seen = [], set()
    for line in str(text).splitlines():
        m = re.match(r"\s*(.+?#\S+)", line)
        if not m:
            continue
        name = m.group(1).strip()
        if norm(name) not in seen:
            seen.add(norm(name))
            names.append(name)
    return names[:10]


def to_int(s):
    digits = re.sub(r"[^\d]", "", str(s))
    return int(digits) if digits else None


# ---------------------------------------------------------------- 저장 파일
class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"saved": [], "window": {}, "on_top": False}
        try:
            with open(DATA_FILE, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:
            log(f"저장 파일 읽기 실패: {e}")

    def save(self):
        with self.lock:
            tmp = DATA_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, DATA_FILE)

    def saved_sorted(self):
        items = list(self.data["saved"])
        items.sort(key=lambda x: x.get("last_at", ""), reverse=True)
        items.sort(key=lambda x: not x.get("fav", False))
        return items

    def upsert(self, result):
        key = norm(result["name"])
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        for item in self.data["saved"]:
            if norm(item["name"]) == key:
                break
        else:
            item = {"name": result["name"], "fav": False}
            self.data["saved"].append(item)
        item["name"] = result["name"]
        item["mmr"] = result.get("mmr")
        item["rank"] = result.get("rank", "")
        item["tier"] = result.get("tier", "")
        item["last_at"] = now

    def remove(self, name):
        key = norm(name)
        self.data["saved"] = [x for x in self.data["saved"] if norm(x["name"]) != key]

    def toggle_fav(self, name):
        key = norm(name)
        for x in self.data["saved"]:
            if norm(x["name"]) == key:
                x["fav"] = not x.get("fav", False)


# ---------------------------------------------------------------- 롤 인게임 정보 (내 PC 안에서만 열리는 라이엇 공식 창구)
_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE  # 127.0.0.1 롤 클라이언트 자체 인증서
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_ctx)
)


def live(path):
    with _opener.open(LIVE_URL + path, timeout=2) as r:
        return json.loads(r.read().decode("utf-8"))


def valid_name(n):
    """'이름#태그' 형태로 이름과 태그가 다 있어야 조회 가능 ('#'만 있으면 이름을 숨긴 플레이어)"""
    return bool(re.fullmatch(r"\s*\S.*#\S+\s*", str(n or "")))


def riot_id(p):
    if p.get("riotIdGameName") and p.get("riotIdTagLine"):
        return f'{p["riotIdGameName"]}#{p["riotIdTagLine"]}'
    for n in (p.get("riotId"), p.get("summonerName")):
        if valid_name(n):
            return n
    return ""


def read_game():
    """게임 중이면 플레이어 정보, 아니면 None"""
    players = live("playerlist")
    if not isinstance(players, list) or len(players) < 2:
        return None
    try:
        me = live("activeplayername")
    except Exception:
        me = ""
    try:
        mode = live("gamestats").get("gameMode", "")
    except Exception:
        mode = ""
    my_team = "ORDER"
    for p in players:
        if me and norm(riot_id(p)) == norm(me):
            my_team = p.get("team", "ORDER")
    out = []
    for i, p in enumerate(players):
        name = riot_id(p)
        out.append({
            "name": name or f"__hidden_{i}",   # 이름을 숨긴 플레이어 (라이엇이 이름을 주지 않음)
            "hidden": not name,
            "champ": p.get("championName", ""),
            "ally": p.get("team") == my_team,
            "me": bool(me) and bool(name) and norm(name) == norm(me),
        })
    return {"mode": mode, "phase": "ingame", "players": out}


# ---------------------------------------------------------------- 롤 클라이언트(LCU) - 픽창 정보
LOCKFILE_DIRS = [
    r"C:\Riot Games\League of Legends",
    r"D:\Riot Games\League of Legends",
    r"E:\Riot Games\League of Legends",
    r"C:\Program Files\Riot Games\League of Legends",
    r"C:\Program Files (x86)\Riot Games\League of Legends",
]


class Lcu:
    """롤 클라이언트가 내 PC 안에 열어두는 창구. 접속 정보는 lockfile 또는 실행 중인 클라이언트에서 읽음"""

    def __init__(self):
        self.port = None
        self.auth = None
        self.champs = {}
        self.roles = {}   # 챔피언id -> 라이엇 분류 첫 번째 (tank, support, mage, marksman, fighter, assassin)
        self._last_search = 0
        self._diag_seen = set()

    def diag(self, msg):
        """같은 내용은 한 번만 기록"""
        if msg not in self._diag_seen:
            self._diag_seen.add(msg)
            log("[픽창] " + msg)

    def _from_lockfile(self):
        for d in LOCKFILE_DIRS:
            p = os.path.join(d, "lockfile")
            if os.path.exists(p):
                try:
                    parts = open(p, encoding="utf-8").read().strip().split(":")
                    return parts[2], parts[3]
                except Exception:
                    pass
        return None

    def _from_process(self):
        if os.name != "nt":
            return None
        import subprocess
        cmd = ("Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
               "| Select-Object -ExpandProperty CommandLine")
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, text=True, timeout=8,
                creationflags=0x08000000,  # 검은 창 안 뜨게
            ).stdout
        except Exception:
            return None
        port = re.search(r"--app-port=(\d+)", out or "")
        token = re.search(r"--remoting-auth-token=([\w\-]+)", out or "")
        if port and token:
            return port.group(1), token.group(1)
        return None

    def _connect(self):
        found = self._from_lockfile()
        if not found and time.time() - self._last_search > 30:  # 클라이언트 탐색은 30초에 한 번만
            self._last_search = time.time()
            if lol_running():          # 롤이 꺼져 있으면 굳이 찾지 않음
                found = self._from_process()
        self.diag(f"클라이언트 접속 정보: {'찾음' if found else '못 찾음'}")
        if found:
            import base64
            self.port = found[0]
            self.auth = "Basic " + base64.b64encode(f"riot:{found[1]}".encode()).decode()
        return bool(found)

    def get(self, path):
        if not self.port and not self._connect():
            raise ConnectionError("롤 클라이언트 없음")
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}",
                                     headers={"Authorization": self.auth, "Accept": "application/json"})
        try:
            with _opener.open(req, timeout=4) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except Exception:
            self.port = None  # 클라이언트 재시작 등 -> 다음에 다시 연결
            raise

    def post(self, path):
        """클라이언트 버튼을 누르는 것과 같은 요청 (대기석 교체 등). 실패하면 (False, 이유)"""
        if not self.port and not self._connect():
            return False, "롤 클라이언트를 찾지 못했어요"
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}", data=b"", method="POST",
                                     headers={"Authorization": self.auth, "Accept": "application/json"})
        try:
            with _opener.open(req, timeout=4) as r:
                r.read()
            return True, ""
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode("utf-8")).get("message", "")
            except Exception:
                msg = ""
            return False, msg or f"HTTP {e.code}"
        except Exception as e:
            self.port = None
            return False, str(e)

    def get_raw(self, path):
        """그림 같은 파일을 그대로 받기"""
        if not self.port and not self._connect():
            raise ConnectionError("롤 클라이언트 없음")
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}", headers={"Authorization": self.auth})
        try:
            with _opener.open(req, timeout=6) as r:
                return r.read()
        except urllib.error.HTTPError:
            raise
        except Exception:
            self.port = None
            raise

    def champ_name(self, cid):
        if not cid:
            return ""
        if not self.champs:
            try:
                for c in self.get("/lol-game-data/assets/v1/champion-summary.json"):
                    self.champs[c["id"]] = c.get("name", "")
                    self.roles[c["id"]] = (c.get("roles") or [""])[0]
            except Exception:
                pass
        return self.champs.get(cid, "")

    def read_champ_select(self):
        """픽창이면 우리 팀 정보, 아니면 None. 클라이언트에 이름이 공개된(VISIBLE) 사람만 다룸"""
        phase = self.get("/lol-gameflow/v1/gameflow-phase")
        self.diag(f"클라이언트 단계: {phase}")
        if phase != "ChampSelect":
            return None
        s = self.get("/lol-champ-select/v1/session")
        try:
            mode = self.get("/lol-gameflow/v1/session")["gameData"]["queue"].get("gameMode", "")
        except Exception:
            mode = ""
        players, skipped = [], []
        for p in s.get("myTeam", []):
            if p.get("nameVisibilityType") == "HIDDEN":
                skipped.append({"cellId": p.get("cellId"), "why": "HIDDEN"})
                continue  # 클라이언트에서 가려진 이름은 조회하지 않음
            name = ""
            if p.get("gameName") and p.get("tagLine"):
                name = f'{p["gameName"]}#{p["tagLine"]}'
            else:
                for path in ([f'/lol-summoner/v2/summoners/puuid/{p["puuid"]}'] if p.get("puuid") else []) + \
                            ([f'/lol-summoner/v1/summoners/{p["summonerId"]}'] if p.get("summonerId") else []):
                    try:
                        sm = self.get(path)
                        if sm.get("gameName") and sm.get("tagLine"):
                            name = f'{sm["gameName"]}#{sm["tagLine"]}'
                            break
                        self.diag(f"이름 없는 응답 {path.split('/')[2]}: 키={sorted(sm.keys())[:15]}")
                    except Exception as e:
                        self.diag(f"이름 조회 실패 {path.split('/')[2]}: {e}")
            if not name:
                skipped.append({"cellId": p.get("cellId"), "why": "이름 못 읽음",
                                "vis": p.get("nameVisibilityType"), "puuid": bool(p.get("puuid")),
                                "sid": bool(p.get("summonerId")), "keys": sorted(p.keys())})
                continue
            players.append({
                "name": name,
                "champ": self.champ_name(p.get("championId")),
                "ally": True,
                "me": p.get("cellId") == s.get("localPlayerCellId"),
            })
        if skipped:
            self.diag(f"팀 {len(s.get('myTeam', []))}명 중 {len(skipped)}명 빠짐: " + json.dumps(skipped, ensure_ascii=False))
        if not players:
            self.diag("픽창인데 팀원 이름을 못 읽음: " + json.dumps(
                [{k: p.get(k) for k in ("cellId", "nameVisibilityType", "gameName", "tagLine")}
                 | {"has_puuid": bool(p.get("puuid")), "keys": sorted(p.keys())} for p in s.get("myTeam", [])],
                ensure_ascii=False))
            return None
        # 대기석 (증바람·칼바람): 클라이언트 화면에 보이는 것과 같은 정보
        my_cid = 0
        for p in s.get("myTeam", []):
            if p.get("cellId") == s.get("localPlayerCellId"):
                my_cid = p.get("championId") or 0
        bench = [{"id": c.get("championId"), "name": self.champ_name(c.get("championId"))}
                 for c in s.get("benchChampions", []) if c.get("championId")]
        return {"mode": mode, "phase": "champselect", "players": players,
                "bench_enabled": bool(s.get("benchEnabled")), "bench": bench,
                "my_champ": {"id": my_cid, "name": self.champ_name(my_cid)} if my_cid else None}


# ---------------------------------------------------------------- 칼바람 분석기 사이트 조회
# 사이트 화면의 검색창에 이름을 넣고 '점수 보기'를 누른 뒤 결과 표를 읽어옴 (사람이 하는 것과 동일)
FIND_TABLE = (
    "function __mmrTable(){return Array.prototype.slice.call(document.querySelectorAll('table'))"
    ".find(function(t){return /MMR/.test(t.innerText)&&/닉네임/.test(t.innerText);});}"
)

FILL_JS = FIND_TABLE + """
(function(text){
  var ta=document.querySelector('textarea');
  var btn=Array.prototype.slice.call(document.querySelectorAll('button'))
      .find(function(b){return b.textContent.trim()==='점수 보기';});
  if(!ta||!btn) return 'notready';
  var t=__mmrTable(); window.__mmrBefore=t?t.innerText:'';
  var setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;
  setter.call(ta,text);
  ta.dispatchEvent(new Event('input',{bubbles:true}));
  ta.dispatchEvent(new Event('change',{bubbles:true}));
  btn.click();
  return 'ok';
})(%s)
"""

READ_JS = FIND_TABLE + """
(function(){
  var t=__mmrTable();
  var err=document.body.innerText.indexOf('못 받았습니다')>=0;
  if(!t) return JSON.stringify({changed:false,rows:[],err:err});
  var heads=Array.prototype.slice.call(t.querySelectorAll('th')).map(function(h){return h.innerText.trim();});
  function col(word){for(var i=0;i<heads.length;i++){if(heads[i].indexOf(word)>=0)return i;}return -1;}
  var idx={rank:col('순위'),name:col('닉네임'),champ:col('챔피언'),mmr:col('MMR')};
  var rows=[];
  Array.prototype.slice.call(t.querySelectorAll('tr')).forEach(function(tr){
    var cells=Array.prototype.slice.call(tr.querySelectorAll('td'));
    if(!cells.length) return;
    function cell(i){
      if(i<0||!cells[i]) return '';
      var txt=cells[i].innerText.trim();
      if(txt) return txt;
      return Array.prototype.slice.call(cells[i].querySelectorAll('img'))
        .map(function(im){return im.alt||im.title||'';}).filter(Boolean).join(', ');
    }
    var timg=(idx.mmr>=0&&cells[idx.mmr])?cells[idx.mmr].querySelector('img.am-tier, img[alt]'):null;
    rows.push({rank:cell(idx.rank),name:cell(idx.name),champ:cell(idx.champ),mmr:cell(idx.mmr),
               tier:timg?(timg.alt||timg.title||''):''});
  });
  return JSON.stringify({changed:t.innerText!==window.__mmrBefore,rows:rows,err:err});
})()
"""


SITE_DOWN_MSG = "칼바람 분석기 조회가 안 되고 있어요. 사이트가 복구되면 자동으로 다시 돼요."


class SiteLookup:
    def __init__(self):
        self.window = None
        self.lock = threading.Lock()
        self.down = False          # 사이트가 결과를 못 주는 중인지
        self.on_status = None      # 상태가 바뀌면 화면에 알림

    def _set_down(self, down):
        if down != self.down:
            self.down = down
            log("[사이트] " + ("칼바람 분석기 조회 실패 - 사이트 문제로 보임" if down else "칼바람 분석기 조회 복구"))
            if self.on_status:
                try:
                    self.on_status(down)
                except Exception:
                    pass

    def _eval(self, js):
        return self.window.evaluate_js(js)

    def lookup(self, names):
        """names -> [{name, mmr, rank, champ, found}]"""
        if not names:
            return []
        with self.lock:
            # 페이지 준비될 때까지 대기
            for _ in range(60):
                try:
                    if self._eval(FILL_JS % json.dumps("\n".join(names), ensure_ascii=False)) == "ok":
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("칼바람 분석기 사이트를 불러오지 못했어요. 인터넷 연결을 확인해 주세요.")

            wanted = {norm(n) for n in names}
            rows, last, stable, start, site_err = [], None, 0, time.time(), False
            while time.time() - start < 12:
                time.sleep(0.4)
                try:
                    res = json.loads(self._eval(READ_JS) or "{}")
                except Exception:
                    continue
                rows = res.get("rows", [])
                site_err = bool(res.get("err")) and not rows
                if site_err and time.time() - start > 3:
                    break
                got = {norm(r["name"]) for r in rows}
                ready = res.get("changed") or (time.time() - start > 3 and wanted <= got)
                if ready and rows:
                    stable = stable + 1 if rows == last else 0
                    if stable >= 1:
                        break
                last = rows

            if not rows:
                # 결과 표가 아예 안 나옴 = 사이트 쪽 문제. '못 찾음'으로 저장하지 않고 오류로 알림
                self._set_down(True)
                raise RuntimeError(SITE_DOWN_MSG)
            self._set_down(False)

        by_name = {norm(r["name"]): r for r in rows}
        out = []
        for n in names:
            r = by_name.get(norm(n))
            out.append({
                "name": n,
                "found": bool(r and to_int(r.get("mmr")) is not None),
                "mmr": to_int(r["mmr"]) if r else None,
                "rank": (r or {}).get("rank", ""),
                "tier": (r or {}).get("tier", ""),
                "champ": (r or {}).get("champ", ""),
            })
        return out


# ---------------------------------------------------------------- 게임 그림/이름 (챔피언·아이템·증강)
CDRAGON_DATA = "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/ko_kr/v1/"
CDRAGON_ASSETS = "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/"
ASSET_DIR = os.path.join(DATA_DIR, "assets")


def _clean_desc(text):
    """게임 설명의 꾸밈 태그(<br>, <stats> 등)를 없애고 읽기 좋은 글자로"""
    t = re.sub(r"(?i)<br\s*/?>", "\n", str(text or ""))
    t = re.sub(r"(?i)</(li|p|passive|active|stats|mainText)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t.strip()


class Assets:
    """롤 클라이언트(켜져 있을 때) 또는 CommunityDragon에서 이름/그림을 받아 PC에 저장해 두고 씀"""
    FILES = {"champs": "champion-summary.json", "items": "items.json", "augs": "cherry-augments.json"}

    def __init__(self, lcu):
        self.lcu = lcu
        self.meta = {}           # kind -> {id: {"name":..., "icon":..., "rarity":...}}
        self._tried = {}
        self._desc_ok, self._desc_tried = False, 0
        self._lock = threading.Lock()
        os.makedirs(os.path.join(ASSET_DIR, "icons"), exist_ok=True)

    def _fetch_json(self, fname):
        try:
            return self.lcu.get("/lol-game-data/assets/v1/" + fname)
        except Exception:
            pass
        req = urllib.request.Request(CDRAGON_DATA + fname, headers={"User-Agent": "JeungbaramMMR"})
        with _web_open(req, 20) as r:
            return json.loads(r.read().decode("utf-8"))

    def _parse(self, kind, rows):
        out = {}
        for x in rows or []:
            i = x.get("id")
            if i is None:
                continue
            if kind == "champs":
                if i <= 0:
                    continue
                out[i] = {"name": x.get("name", ""), "icon": x.get("squarePortraitPath") or f"/lol-game-data/assets/v1/champion-icons/{i}.png"}
            elif kind == "items":
                out[i] = {"name": x.get("name", ""), "icon": x.get("iconPath", ""), "desc": _clean_desc(x.get("description", ""))}
            else:
                out[i] = {"name": x.get("nameTRA") or x.get("name", ""), "icon": x.get("augmentSmallIconPath") or x.get("augmentLargeIconPath", ""),
                          "rarity": x.get("rarity", ""),
                          "desc": _clean_desc(x.get("summaryDescription") or x.get("descriptionTRA") or x.get("description", ""))}
        return out

    def ensure(self, kind):
        meta = self._ensure(kind)
        # 증강 설명이 비어 있으면 롤이 켜져 있을 때 5분마다 한 번 보충 시도
        if kind == "augs" and meta and not self._desc_ok and time.time() - self._desc_tried > 300:
            self._desc_tried = time.time()
            if any(v.get("desc") for v in meta.values()):
                self._desc_ok = True
            elif self._fill_aug_desc(meta):
                self._desc_ok = True
                try:
                    with open(os.path.join(ASSET_DIR, "augs.v2.json"), "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False)
                except Exception:
                    pass
        return meta

    def _ensure(self, kind):
        """목록이 없으면 불러옴 (실패하면 1분 뒤 다시 시도). PC에 저장된 목록은 하루 동안 그대로 사용"""
        if self.meta.get(kind):
            return self.meta[kind]
        with self._lock:
            if self.meta.get(kind):
                return self.meta[kind]
            cache = os.path.join(ASSET_DIR, kind + ".v2.json")
            fresh = os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 86400
            if fresh:
                try:
                    with open(cache, encoding="utf-8") as f:
                        self.meta[kind] = {int(k): v for k, v in json.load(f).items()}
                        return self.meta[kind]
                except Exception:
                    pass
            if time.time() - self._tried.get(kind, 0) < 60:
                return self.meta.get(kind, {})
            self._tried[kind] = time.time()
            try:
                parsed = self._parse(kind, self._fetch_json(self.FILES[kind]))
                if parsed:
                    self.meta[kind] = parsed
                    with open(cache, "w", encoding="utf-8") as f:
                        json.dump(parsed, f, ensure_ascii=False)
            except Exception as e:
                log(f"{kind} 목록 불러오기 실패: {e}")
                if os.path.exists(cache):   # 오래된 저장본이라도 사용
                    try:
                        with open(cache, encoding="utf-8") as f:
                            self.meta[kind] = {int(k): v for k, v in json.load(f).items()}
                    except Exception:
                        pass
            return self.meta.get(kind, {})

    def _fill_aug_desc(self, parsed):
        """증강 설명이 비어 있으면 롤 클라이언트의 증바람 전용 목록에서 찾아봄"""
        for path in ("/lol-game-data/assets/v1/kiwi-augments.json", "/lol-game-data/assets/v1/kiwi/augments.json"):
            try:
                rows = self.lcu.get(path)
            except Exception as e:
                self.lcu.diag(f"증강 설명 목록 없음: {path} ({e})")
                continue
            n = 0
            for x in rows or []:
                i = x.get("id")
                desc = _clean_desc(x.get("tooltip") or x.get("descriptionTRA") or x.get("summaryDescription")
                                   or x.get("desc") or x.get("description") or "")
                if i in parsed and desc:
                    parsed[i]["desc"] = desc
                    n += 1
            self.lcu.diag(f"증강 설명 목록 {path}: {n}개 채움, 항목={sorted((rows or [{}])[0].keys())[:15]}")
            if n:
                return True
        return False

    def name(self, kind, i, default=""):
        return (self.ensure(kind).get(i) or {}).get("name") or default

    def champ_id(self, name):
        if not name:
            return None
        for i, v in self.ensure("champs").items():
            if v.get("name") == name:
                return i
        return None

    def icon(self, kind, i):
        """그림을 data URI로 (PC에 저장해 두고 재사용)"""
        import base64
        info = self.ensure(kind).get(i)
        path = (info or {}).get("icon") or ""
        if not path:
            return ""
        fn = os.path.join(ASSET_DIR, "icons", re.sub(r"[^\w.-]", "_", f"{kind}_{i}") + ".png")
        if not os.path.exists(fn):
            data = None
            try:
                data = self.lcu.get_raw(path)
            except Exception:
                pass
            if not data:
                rel = path.split("/lol-game-data/assets/", 1)[-1].lower()
                try:
                    req = urllib.request.Request(CDRAGON_ASSETS + rel, headers={"User-Agent": "JeungbaramMMR"})
                    with _web_open(req, 15) as r:
                        data = r.read()
                except Exception as e:
                    log(f"그림 불러오기 실패 {kind} {i}: {e}")
                    return ""
            with open(fn, "wb") as f:
                f.write(data)
        with open(fn, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()


# ---------------------------------------------------------------- 프로 선수 (Leaguepedia 공개 데이터)
PRO_URL = ("https://lol.fandom.com/wiki/Special:CargoExport?tables=Players"
           "&fields=ID,Team,Role,SoloqueueIds"
           "&where=SoloqueueIds%20LIKE%20%22%25KR:%25%22%20AND%20IsRetired%3D%22No%22"
           "&limit=5000&format=json")


def _parse_kr_ids(text):
    """위키 글자("KR: Hide on bush#KR1<br>EUW: ...")에서 한국 서버 계정만 뽑기"""
    import html
    t = html.unescape(html.unescape(str(text or "")))
    t = t.replace("'" * 3, "")          # 위키 굵게 표시 제거
    out = []
    for part in re.split(r"(?i)<br\s*/?>|\n", t):
        m = re.match(r"\s*KR\s*:\s*(.+)", part)
        if not m:
            continue
        for one in re.split(r"[,/]", m.group(1)):   # 라이엇 ID에는 , / 가 들어갈 수 없음
            one = re.sub(r"<[^>]+>", "", one).strip()
            if valid_name(one):
                out.append(one)
            elif one and "#" not in one and len(one) <= 16:
                out.append(one + "#KR1")   # 라이엇 ID 이전 소환사명 -> 한국 서버 기본 태그
    return out


class ProList:
    """현역 프로의 한국 서버 솔로랭크 계정 (Leaguepedia, 하루 한 번 갱신)"""

    def __init__(self):
        self.map = {}
        self._tried = 0
        self._lock = threading.Lock()
        self.file = os.path.join(DATA_DIR, "assets", "pros.json")

    def ensure(self):
        if self.map and os.path.exists(self.file) and time.time() - os.path.getmtime(self.file) < 86400:
            return self.map
        with self._lock:
            if not self.map and os.path.exists(self.file):
                try:
                    with open(self.file, encoding="utf-8") as f:
                        self.map = json.load(f)
                except Exception:
                    pass
            stale = not os.path.exists(self.file) or time.time() - os.path.getmtime(self.file) >= 86400
            if stale and time.time() - self._tried > 600:
                self._tried = time.time()
                try:
                    req = urllib.request.Request(PRO_URL, headers={"User-Agent": "JeungbaramMMR (personal app)"})
                    with _web_open(req, 30) as r:
                        rows = json.loads(r.read().decode("utf-8"))
                    m = {}
                    for x in rows:
                        for rid in _parse_kr_ids(x.get("SoloqueueIds")):
                            m[norm(rid)] = {"player": x.get("ID", ""), "team": x.get("Team") or "", "role": x.get("Role") or ""}
                    if m:
                        self.map = m
                        os.makedirs(os.path.dirname(self.file), exist_ok=True)
                        with open(self.file, "w", encoding="utf-8") as f:
                            json.dump(m, f, ensure_ascii=False)
                        log(f"프로 선수 목록 갱신: 계정 {len(m)}개")
                except Exception as e:
                    log(f"프로 선수 목록 불러오기 실패: {e}")
        return self.map

    def get(self, name):
        if not name:
            return None
        return self.ensure().get(norm(name))


PROS = ProList()


# ---------------------------------------------------------------- MY MMR (내 MMR 기록 + 내 게임 기록)
SNAPSHOT_HOURS = 3          # 앱이 켜져 있으면 이 간격으로 내 MMR 기록
GAME_MODES = ("KIWI",)      # 증바람(아수라장)만 기록
MAX_HISTORY = 3000
MAX_GAMES = 1500


def _rank_parts(rank):
    n = re.findall(r"\d+", str(rank or "").replace(",", ""))
    return (int(n[0]), int(n[1])) if len(n) >= 2 else (None, None)


class MyMmr:
    """아이디(계정)마다 따로 저장: MMR 기록(칼바람 분석기) + 게임 기록(롤 클라이언트 전적)

    store.data["accounts"] = {norm(아이디): {"id": "닉네임#태그", "puuid": "", "mmr_history": [...], "games": [...]}}
    store.data["my_id"]    = MY MMR 화면에서 지금 보고 있는 아이디
    """

    def __init__(self, api, store, site, lcu):
        self.api, self.store, self.site, self.lcu = api, store, site, lcu
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()   # 전적 불러오기는 한 번에 하나만
        self.assets = Assets(lcu)
        self._diag_done = False
        self._migrate()
        for a in list(self.store.data["accounts"].values()):
            self._dedupe(a)

    # ---- 저장 구조
    def _migrate(self):
        """예전 버전(아이디 하나에 기록이 섞여 저장)을 아이디별 구조로 옮기기"""
        d = self.store.data
        d.setdefault("my_id", "")
        if "accounts" not in d:
            d["accounts"] = {}
            if d.get("my_id"):
                d["accounts"][norm(d["my_id"])] = {"id": d["my_id"], "puuid": "",
                                                   "mmr_history": d.get("mmr_history", []), "games": d.get("games", [])}
            d.pop("mmr_history", None)
            d.pop("games", None)
            self.store.save()
            log("MY MMR 저장 구조를 아이디별로 바꿨어요")

    def _acc(self, name, create=True):
        if not name:
            return None
        accs = self.store.data["accounts"]
        k = norm(name)
        if k not in accs and create:
            accs[k] = {"id": name, "puuid": "", "mmr_history": [], "games": []}
        return accs.get(k)

    def champ_record(self):
        """챔피언별 내 전적 (모든 계정 합산, 3분 안에 끝난 다시하기 판 제외) -> {챔피언id: [판수, 승수]}"""
        rec = {}
        for a in list(self.store.data.get("accounts", {}).values()):
            for g in list(a.get("games", [])):
                cid = g.get("champ_id")
                if not cid or (g.get("dur") or 0) < 180:
                    continue
                r = rec.setdefault(cid, [0, 0])
                r[0] += 1
                r[1] += 1 if g.get("win") else 0
        return rec

    ROLE_KO = {"support": "인챈터", "tank": "탱커", "mage": "메이지",
               "marksman": "딜러", "fighter": "딜러", "assassin": "딜러"}
    ROLE_TIP = {"인챈터": "앞에 나서지 말고 뒤에서 살아남기. 딜은 신경 안 써도 돼요.",
                "탱커": "많이 맞아주되 죽지는 않기. 한타를 빨리 열어 게임을 짧게.",
                "메이지": "안전한 거리에서 딜 넣기. 죽지 않는 게 먼저예요.",
                "딜러": "한타에 같이 들어가기. 혼자 앞서 나가 죽지 않기."}

    def champ_tips(self, ids, roles):
        """챔피언별 목표치 - 내가 이긴 판들의 평균 성적. 칼바람 분석기 점수를 계산하는 게 아니라 참고용 목표.
        그 챔피언으로 이긴 판이 3판 이상이면 챔피언 기준, 아니면 같은 역할군 기준"""
        def deaths(g):
            try:
                return int(str(g.get("kda", "")).split("/")[1])
            except Exception:
                return None
        games = [g for a in list(self.store.data.get("accounts", {}).values()) for g in list(a.get("games", []))
                 if g.get("champ_id") and (g.get("dur") or 0) >= 180]
        role_of = lambda cid: self.ROLE_KO.get(roles.get(cid, ""), "")
        mean = lambda xs: sum(xs) / len(xs) if xs else None
        out = {}
        for cid in ids:
            role = role_of(cid)
            if not role:
                continue
            mine = [g for g in games if g["champ_id"] == cid]
            pool, basis = mine, self.lcu.champ_name(cid)
            if sum(1 for g in mine if g.get("win")) < 3:
                pool, basis = [g for g in games if role_of(g["champ_id"]) == role], role
            W = [g for g in pool if g.get("win")]
            L = [g for g in pool if not g.get("win")]
            tip = {"role": role, "tip": self.ROLE_TIP[role], "lines": [], "basis": ""}
            if len(W) >= 2:
                im = lambda xs, k: mean([(g.get("impact") or {}).get(k) for g in xs if (g.get("impact") or {}).get(k) is not None])
                dw = mean([d for d in map(deaths, W) if d is not None])
                dl = mean([d for d in map(deaths, L) if d is not None])
                if dw is not None:
                    tip["lines"].append(f"데스 {round(dw)} 이하" + (f" (진 판은 평균 {round(dl)})" if dl is not None else ""))
                if role == "인챈터" and im(W, "taken") is not None:
                    tip["lines"].append(f"받은 피해 팀의 {round(im(W, 'taken'))}% 정도로 낮게")
                elif role == "탱커" and im(W, "taken") is not None:
                    tip["lines"].append(f"받은 피해 팀의 {round(im(W, 'taken'))}% 이상 맡기")
                elif im(W, "dmg") is not None:
                    tip["lines"].append(f"딜 비중 {round(im(W, 'dmg'))}% 이상")
                if role == "딜러" and im(W, "kp") is not None:
                    tip["lines"].append(f"킬 관여 {round(im(W, 'kp'))}% 이상")
                tip["basis"] = f"{basis} 이긴 판 {len(W)}판 평균"
            else:
                tip["basis"] = f"{role} 기록이 아직 적어요"
            out[str(cid)] = tip
        return out

    def _selected(self):
        return self._acc(self.store.data.get("my_id"), create=False)

    # ---- 롤에 로그인된 계정
    def client_account(self):
        """(닉네임#태그, puuid) 또는 ("", "")"""
        try:
            me = self.lcu.get("/lol-summoner/v1/current-summoner")
            if me.get("gameName") and me.get("tagLine"):
                return f'{me["gameName"]}#{me["tagLine"]}', me.get("puuid", "")
        except Exception:
            pass
        return "", ""

    def detect_id(self):
        return self.client_account()[0]

    def _acc_for_client(self, name, puuid):
        """롤에 로그인된 계정의 저장 칸. 같은 계정(puuid)이 예전 닉네임으로 저장돼 있으면 새 닉네임으로 이름만 바꿈"""
        accs = self.store.data["accounts"]
        if puuid:
            for k, a in list(accs.items()):
                if a.get("puuid") == puuid and k != norm(name):
                    old = a["id"]
                    accs.pop(k)
                    a["id"] = name
                    tgt = accs.get(norm(name))
                    if tgt:   # 새 닉네임 칸이 이미 있으면 합치기
                        known = {g["id"] for g in tgt["games"]}
                        tgt["games"] += [g for g in a["games"] if g["id"] not in known]
                        tgt["games"].sort(key=lambda x: x.get("t", ""))
                        tgt["mmr_history"] = sorted(tgt["mmr_history"] + a["mmr_history"], key=lambda x: x["t"])
                    else:
                        accs[norm(name)] = a
                    if norm(self.store.data.get("my_id", "")) == norm(old):
                        self.store.data["my_id"] = name
                    log(f"닉네임 변경 감지: {old} -> {name}")
                    break
        a = self._acc(name)
        a["id"] = name
        if puuid:
            a["puuid"] = puuid
        return a

    def watch_client(self):
        """롤에 다른 계정으로 로그인하면 MY MMR을 그 계정으로 자동 전환"""
        last = None
        while True:
            try:
                name, puuid = self.client_account()
                key = puuid or norm(name)
                if name and key != last:
                    first = last is None
                    last = key
                    with self._lock:
                        self._acc_for_client(name, puuid)
                        changed = norm(self.store.data.get("my_id", "")) != norm(name)
                        self.store.data["my_id"] = name
                        self.store.save()
                    if changed or first:
                        if changed:
                            log(f"로그인 계정으로 전환: {name}")
                        self.api._push("onMyUpdate", self.data())
                        threading.Thread(target=self.refresh, args=("로그인",), daemon=True).start()
            except Exception as e:
                log(f"로그인 계정 확인 실패: {e}")
            time.sleep(10)

    # ---- 아이디 선택 / 추가 / 삭제 (기록은 절대 지우지 않음)
    def set_id(self, text):
        names = parse_names(text)
        if not names:
            return {"error": "닉네임#태그 형식으로 적어주세요. (예: 홍길동#KR1)"}
        with self._lock:
            a = self._acc(names[0])
            a["id"] = names[0]
            self.store.data["my_id"] = names[0]
            self.store.save()
        threading.Thread(target=self.refresh, daemon=True).start()
        return self.data()

    def remove_id(self, name):
        with self._lock:
            self.store.data["accounts"].pop(norm(name), None)
            if norm(self.store.data.get("my_id", "")) == norm(name):
                rest = list(self.store.data["accounts"].values())
                self.store.data["my_id"] = rest[0]["id"] if rest else ""
            self.store.save()
        return self.data()

    # ---- MMR 기록 (칼바람 분석기): 저장된 아이디 전부 한 번에
    def snapshot(self, why):
        accs = list(self.store.data["accounts"].values())
        names = [a["id"] for a in accs if a.get("id")]
        results = []
        for i in range(0, len(names), 10):
            try:
                results += self.site.lookup(names[i:i + 10])
            except Exception as e:
                log(f"MMR 기록 실패: {e}")
                return
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            for r in results:
                a = self._acc(r["name"], create=False)
                if not a or not r.get("found"):
                    continue
                rk, total = _rank_parts(r.get("rank"))
                point = {"t": now, "mmr": r.get("mmr"), "rank": rk, "total": total,
                         "rank_text": r.get("rank", ""), "tier": r.get("tier", ""), "why": why}
                h = a.setdefault("mmr_history", [])
                # 10분 안에 또 기록하면 마지막 것을 갱신
                if h and (datetime.fromisoformat(now) - datetime.fromisoformat(h[-1]["t"])).total_seconds() < 600:
                    h[-1] = point
                else:
                    h.append(point)
                del h[:-MAX_HISTORY]
            self.store.save()

    # ---- 게임 기록 (롤 클라이언트)
    def _find_player(self, d, puuid="", name=""):
        idents = {pi.get("participantId"): (pi.get("player") or {}) for pi in d.get("participantIdentities", [])}
        for p in d.get("participants", []):
            pl = idents.get(p.get("participantId"), {})
            full = f'{pl.get("gameName", "")}#{pl.get("tagLine", "")}'
            if (puuid and pl.get("puuid") == puuid) or (name and norm(full) == norm(name)):
                return p
        return None

    def _parse_game(self, d, puuid="", name=""):
        me = self._find_player(d, puuid, name)
        if not me:
            return None
        idents = {pi.get("participantId"): (pi.get("player") or {}) for pi in d.get("participantIdentities", [])}
        st = me.get("stats", {}) or {}
        if not self._diag_done:
            self._diag_done = True
            keys = sorted(k for k in list(st.keys()) + list(me.keys()) if "ug" in k.lower())
            self.lcu.diag(f"전적 기록의 증강 관련 항목: {keys}")
        aug_ids = [st.get(f"playerAugment{i}") or me.get(f"playerAugment{i}") for i in range(1, 7)]
        people = []
        for p in d.get("participants", []):
            if p is me:
                continue
            pl = idents.get(p.get("participantId"), {})
            pname = f'{pl["gameName"]}#{pl["tagLine"]}' if pl.get("gameName") and pl.get("tagLine") else ""
            people.append({"name": pname, "champ": self.lcu.champ_name(p.get("championId")), "champ_id": p.get("championId"),
                           "ally": p.get("teamId") == me.get("teamId")})
        # 영향력: 우리 팀 안에서 내 몫 (딜량 / 받은 피해 / 킬+어시스트), 킬 관여율
        team = [p for p in d.get("participants", []) if p.get("teamId") == me.get("teamId")]
        sv = lambda p, k: (p.get("stats") or {}).get(k, 0) or 0
        def share(f):
            tot = sum(f(p) for p in team)
            return round(f(me) / tot * 100, 1) if tot else None
        dmg = share(lambda p: sv(p, "totalDamageDealtToChampions"))
        taken = share(lambda p: sv(p, "totalDamageTaken"))
        ka = share(lambda p: sv(p, "kills") + sv(p, "assists"))
        team_kills = sum(sv(p, "kills") for p in team)
        parts = [x for x in (dmg, taken, ka) if x is not None]
        impact = {"dmg": dmg, "taken": taken, "ka": ka,
                  "kp": min(100, round((sv(me, "kills") + sv(me, "assists")) / team_kills * 100)) if team_kills else None,
                  "score": round(sum(parts) / len(parts), 1) if parts else None}
        # 게임 중에 조회해 둔 MMR이 있으면 그대로 저장 (게임 당시 값)
        mmrs = {}
        for x in people + [{"name": name}]:
            c = self.api._cache.get(norm(x["name"])) if x.get("name") else None
            if c:
                mmrs[norm(x["name"])] = {"mmr": c.get("mmr"), "tier": c.get("tier", ""), "found": c.get("found", False)}
        created = d.get("gameCreation") or 0
        return {
            "impact": impact, "mmrs": mmrs, "mmr_at": "game" if mmrs else "",
            "owner_ok": True,
            "id": d.get("gameId"),
            "t": datetime.fromtimestamp(created / 1000).isoformat(timespec="seconds") if created else "",
            "dur": d.get("gameDuration", 0),
            "mode": d.get("gameMode", ""),
            "win": bool(st.get("win")),
            "champ": self.lcu.champ_name(me.get("championId")),
            "champ_id": me.get("championId"),
            "kda": f'{st.get("kills", 0)}/{st.get("deaths", 0)}/{st.get("assists", 0)}',
            "item_ids": [i for i in (st.get(f"item{n}") for n in range(7)) if i],
            "aug_ids": [a for a in aug_ids if a],
            "allies": [x for x in people if x["ally"]],
            "enemies": [x for x in people if not x["ally"]],
        }

    def _dedupe(self, acc):
        """같은 게임이 두 번 저장된 경우 하나만 남김 (정보가 더 많은 쪽)"""
        with self._lock:
            gs = acc.get("games", [])
            best = {}
            for g in gs:
                k = g.get("id")
                score = len(g.get("mmrs") or {}) + (1 if g.get("impact") else 0)
                if k not in best or score > best[k][0]:
                    best[k] = (score, g)
            if len(best) != len(gs):
                log(f"중복 게임 정리 ({acc.get('id')}): {len(gs) - len(best)}개")
                acc["games"] = sorted((v[1] for v in best.values()), key=lambda x: x.get("t", ""))
                self.store.save()

    def sync_games(self):
        if not self._sync_lock.acquire(blocking=False):
            return 0   # 이미 다른 곳에서 불러오는 중
        try:
            return self._sync_games()
        finally:
            self._sync_lock.release()

    def _sync_games(self):
        name, puuid = self.client_account()
        if not name:
            return 0
        try:
            lst = self.lcu.get("/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex=40")
        except Exception as e:
            if not isinstance(e, ConnectionError):
                log(f"전적 기록 불러오기 실패: {e}")
            return 0
        with self._lock:
            acc = self._acc_for_client(name, puuid)   # 롤에 로그인된 계정 (처음 보는 계정이면 자동 추가)
            if not self.store.data.get("my_id"):
                self.store.data["my_id"] = name
            known = {g["id"] for g in acc["games"]}
        added = 0
        for g in (lst.get("games") or {}).get("games") or []:
            gid = g.get("gameId")
            if gid in known or g.get("gameMode") not in GAME_MODES:
                continue
            try:
                rec = self._parse_game(self.lcu.get(f"/lol-match-history/v1/games/{gid}"), puuid, name)
            except Exception as e:
                log(f"게임 {gid} 불러오기 실패: {e}")
                continue
            if rec:
                with self._lock:
                    if any(x.get("id") == rec["id"] for x in acc["games"]):
                        continue
                    acc["games"].append(rec)
                added += 1
        fixed = self._fix_old_games()
        if added or fixed:
            with self._lock:
                for a in self.store.data["accounts"].values():
                    a["games"].sort(key=lambda x: x.get("t", ""))
                    del a["games"][:-MAX_GAMES]
                self.store.save()
        return added

    def _fix_old_games(self):
        """예전에 저장된 게임 확인 (한 번에 최대 60판):
        - 실제로 그 아이디가 플레이한 게임인지 확인하고, 다른 계정의 게임이면 그 계정으로 옮김
        - 영향력이 없는 게임은 채움"""
        todo = []
        with self._lock:
            for a in self.store.data["accounts"].values():
                for g in a["games"]:
                    if not g.get("owner_ok") or "impact" not in g:
                        todo.append((a, g))
        todo = todo[-60:]
        changed = 0
        for a, g in todo:
            try:
                d = self.lcu.get(f"/lol-match-history/v1/games/{g['id']}")
            except Exception as e:
                if isinstance(e, ConnectionError):
                    break           # 롤이 꺼져 있으면 다음에
                with self._lock:    # 더 이상 받을 수 없는 게임은 그대로 둠
                    g["owner_ok"] = True
                    g.setdefault("impact", {})
                changed += 1
                continue
            owner_name, owner_puuid = a["id"], a.get("puuid", "")
            if not self._find_player(d, owner_puuid, owner_name):
                # 이 아이디가 없는 게임 -> 같은 챔피언을 한 사람이 실제 주인
                idents = {pi.get("participantId"): (pi.get("player") or {}) for pi in d.get("participantIdentities", [])}
                real = next((p for p in d.get("participants", []) if p.get("championId") == g.get("champ_id")), None)
                pl = idents.get((real or {}).get("participantId"), {})
                if real and pl.get("gameName") and pl.get("tagLine"):
                    owner_name, owner_puuid = f'{pl["gameName"]}#{pl["tagLine"]}', pl.get("puuid", "")
                else:
                    owner_name = ""
            rec = self._parse_game(d, owner_puuid, owner_name) if owner_name else None
            with self._lock:
                if rec and norm(owner_name) != norm(a["id"]):
                    # 다른 계정의 게임 -> 옮기기
                    a["games"] = [x for x in a["games"] if x is not g]
                    to = self._acc(owner_name)
                    if owner_puuid:
                        to["puuid"] = owner_puuid
                    rec["mmrs"], rec["mmr_at"] = g.get("mmrs") or {}, g.get("mmr_at", "")
                    if not any(x.get("id") == rec["id"] for x in to["games"]):
                        to["games"].append(rec)
                    log(f"게임 {g['id']}을(를) {a['id']} -> {owner_name} 기록으로 옮김")
                elif rec:
                    g["impact"] = rec["impact"]
                    for k in ("champ_id", "item_ids", "aug_ids"):
                        g.setdefault(k, rec[k])
                    g["owner_ok"] = True
                else:
                    g["owner_ok"] = True
                    g.setdefault("impact", {})
            changed += 1
        return changed

    # ---- 화면으로 보낼 데이터
    def _view_game(self, g):
        """저장된 게임 -> 화면용 (예전 기록은 '아이템 3084' 같은 글자에서 번호를 되살림)"""
        A = self.assets
        item_ids = g.get("item_ids")
        if item_ids is None:
            item_ids = [int(m) for x in g.get("items", []) for m in re.findall(r"^아이템 (\d+)$", x)]
        aug_ids = g.get("aug_ids")
        if aug_ids is None:
            aug_ids = [int(m) for x in g.get("augs", []) for m in re.findall(r"^증강 (\d+)$", x)]
        cid = g.get("champ_id") or A.champ_id(g.get("champ"))
        person = lambda p: {"name": p.get("name", ""), "champ": p.get("champ", ""),
                            "champ_id": p.get("champ_id") or A.champ_id(p.get("champ")),
                            "pro": PROS.get(p.get("name"))}
        augs_meta = A.ensure("augs")
        items_meta = A.ensure("items")
        return {**{k: g.get(k) for k in ("id", "t", "dur", "mode", "win", "kda", "impact", "mmrs", "mmr_at", "mmr_when")},
                "champ": g.get("champ", ""), "champ_id": cid,
                "items": [{"id": i, "name": A.name("items", i, f"아이템 {i}"),
                           "desc": (items_meta.get(i) or {}).get("desc", "")} for i in item_ids],
                "augs": [{"id": a, "name": A.name("augs", a, f"증강 {a}"),
                          "rarity": (augs_meta.get(a) or {}).get("rarity", ""),
                          "desc": (augs_meta.get(a) or {}).get("desc", "")} for a in aug_ids],
                "allies": [person(p) for p in g.get("allies", [])],
                "enemies": [person(p) for p in g.get("enemies", [])]}

    def data(self):
        d = self.store.data
        sel = self._selected() or {"id": d.get("my_id", ""), "mmr_history": [], "games": []}
        h = sel.get("mmr_history", [])
        accounts = [{"id": a["id"], "games": len(a.get("games", [])),
                     "mmr": (a.get("mmr_history") or [{}])[-1].get("mmr"),
                     "tier": (a.get("mmr_history") or [{}])[-1].get("tier", "")}
                    for a in d["accounts"].values()]
        return {"my_id": sel.get("id", ""), "accounts": accounts, "history": h,
                "games": [self._view_game(g) for g in sel.get("games", [])],
                "current": h[-1] if h else None}

    def game_mmrs(self, gid):
        """게임 당시 MMR이 없는 예전 게임: 칼바람 분석기에서 지금 MMR을 조회해 저장"""
        acc = self._selected()
        with self._lock:
            g = next((x for x in (acc or {}).get("games", []) if x.get("id") == gid), None)
        if not g:
            return None
        # 사이트 고장 때 전부 '못 찾음'으로 저장된 판은 다시 조회
        if g.get("mmrs") and len(g["mmrs"]) >= 2 and any(v.get("found") for v in g["mmrs"].values()):
            return self._view_game(g)
        names = [p["name"] for p in g.get("allies", []) + g.get("enemies", []) if p.get("name")]
        names.append(acc["id"])
        names = [n for n in names if n][:10]
        try:
            results = self.site.lookup(names)
        except Exception as e:
            log(f"게임 MMR 조회 실패: {e}")
            return self._view_game(g)
        with self._lock:
            g["mmrs"] = {norm(r["name"]): {"mmr": r.get("mmr"), "tier": r.get("tier", ""), "found": r.get("found", False)}
                         for r in results}
            g["mmr_at"] = "now"
            g["mmr_when"] = datetime.now().strftime("%m-%d %H:%M")
            self.store.save()
        return self._view_game(g)

    def refresh(self, why="새로고침"):
        self.sync_games()
        self.snapshot(why)
        self.api._push("onMyUpdate", self.data())
        return self.data()

    def after_game(self):
        """게임이 끝나고 1분 뒤: 전적 정리 시간 기다렸다가 기록"""
        time.sleep(60)
        self.refresh("게임 후")

    def loop(self):
        time.sleep(15)
        while True:
            try:
                self.refresh("자동")
            except Exception as e:
                log(f"MY MMR 자동 기록 실패: {e}")
            time.sleep(SNAPSHOT_HOURS * 3600)


# ---------------------------------------------------------------- 화면(JS)에서 부르는 기능들
class Api:
    def __init__(self, store, site):
        self._store = store
        self._site = site
        self._main = None
        self._game = None  # 현재 게임 정보 (화면 새로고침 대비)
        self._cache = {}   # 최근 조회한 MMR
        self._my = None
        self._watcher = None
        self._updater = None
        self._refreshed = False
        self._lcu = Lcu()
        self._game_lock = threading.Lock()
        site.on_status = lambda down: self._push("onSiteStatus", down)

    # 화면 -> 파이썬
    def init(self):
        if not self._refreshed:
            self._refreshed = True
            threading.Thread(target=self._refresh_saved_tiers, daemon=True).start()
        return {"saved": self._store.saved_sorted(),
                "on_top": self._store.data.get("on_top", False),
                "game": self._game,
                "site_down": self._site.down}

    def search(self, text):
        names = parse_names(text)
        if not names:
            return {"error": "닉네임#태그 형식으로 적어주세요. (예: 홍길동#KR1)"}
        try:
            results = self._site.lookup(names)
        except Exception as e:
            if str(e) != SITE_DOWN_MSG:
                log(traceback.format_exc())
            return {"error": str(e)}
        for r in results:  # 직접 검색한 아이디는 자동 저장
            self._store.upsert(r)
        self._store.save()
        return {"results": results, "saved": self._store.saved_sorted()}

    def _refresh_saved_tiers(self):
        """예전에 저장돼 칼바람 분석기 티어가 없는 아이디를 앱 시작 때 한 번 다시 조회 (10명씩)"""
        names = [x["name"] for x in self._store.data["saved"] if "tier" not in x]
        for i in range(0, len(names), 10):
            try:
                results = self._site.lookup(names[i:i + 10])
            except Exception as e:
                log(f"저장 아이디 티어 갱신 실패: {e}")
                return
            for r in results:
                if r.get("found") or r.get("tier"):
                    self._store.upsert(r)
                else:  # 기록 없는 계정은 다시 조회하지 않게 표시만
                    for x in self._store.data["saved"]:
                        if norm(x["name"]) == norm(r["name"]):
                            x["tier"] = ""
            self._store.save()
            self._push("onSavedUpdate", self._store.saved_sorted())

    def refresh(self):
        """새로고침: 업데이트 바로 확인 + 게임 중이면 MMR 다시 조회"""
        if self._game:
            threading.Thread(target=self._lookup_game, args=(self._game, True), daemon=True).start()
        result = self._updater.run_once() if self._updater else "latest"
        return {"update": result, "version": APP_VERSION, "saved": self._store.saved_sorted()}

    def my_get(self):
        return self._my.data()

    def my_set_id(self, text):
        return self._my.set_id(text)

    def my_remove_id(self, name):
        return self._my.remove_id(name)

    def icons(self, keys):
        """['c:110', 'i:3084', 'a:2043', ...] -> {키: 그림}"""
        kinds = {"c": "champs", "i": "items", "a": "augs"}
        out = {}
        for k in keys or []:
            try:
                t, i = k.split(":", 1)
                out[k] = self._my.assets.icon(kinds[t], int(i))
            except Exception:
                out[k] = ""
        return out

    def my_game_mmrs(self, gid):
        return self._my.game_mmrs(gid)

    def my_refresh(self):
        return self._my.refresh("새로고침")

    def get_settings(self):
        return {"watch_mode": bool(self._store.data.get("watch_mode")), "can_watch": FROZEN}

    def set_watch(self, on):
        if not FROZEN:
            return {"error": "exe 버전에서만 쓸 수 있어요"}
        try:
            set_autostart(bool(on))
        except Exception as e:
            log(f"자동 실행 설정 실패: {e}")
            return {"error": "윈도우 자동 실행 등록에 실패했어요"}
        self._store.data["watch_mode"] = bool(on)
        self._store.save()
        return self.get_settings()

    def quit_app(self):
        if self._watcher:
            self._watcher.quitting = True
        threading.Thread(target=self._main.destroy, daemon=True).start()
        return True

    def update_now(self):
        return bool(self._updater and self._updater.apply_now())

    def get_version(self):
        return APP_VERSION

    def remove_saved(self, name):
        self._store.remove(name)
        self._store.save()
        return self._store.saved_sorted()

    def toggle_fav(self, name):
        self._store.toggle_fav(name)
        self._store.save()
        return self._store.saved_sorted()

    def set_on_top(self, value):
        self._store.data["on_top"] = bool(value)
        self._store.save()
        if self._main:
            self._main.on_top = bool(value)
        return bool(value)

    def bench_swap(self, cid):
        """대기석 챔피언과 내 챔피언 바꾸기 - 클라이언트에서 대기석 챔피언을 누르는 것과 같음.
        클라이언트가 허락하지 않으면(대기 시간 등) 그대로 실패를 알려주고 다시 시도하지 않음"""
        try:
            cid = int(cid)
        except Exception:
            return {"ok": False, "msg": "잘못된 챔피언"}
        g = self._game or {}
        if g.get("phase") != "champselect" or cid not in [b["id"] for b in g.get("bench") or []]:
            return {"ok": False, "msg": "지금 대기석에 없는 챔피언이에요"}
        ok, msg = self._lcu.post(f"/lol-champ-select/v1/session/bench/swap/{cid}")
        if not ok:
            log(f"[대기석] 교체 실패 {cid}: {msg}")
            return {"ok": False, "msg": "지금은 바꿀 수 없어요. 클라이언트에서 직접 눌러 보세요."}
        return {"ok": True, "msg": ""}

    def refresh_game(self):
        if self._game:
            threading.Thread(target=self._lookup_game, args=(self._game, True), daemon=True).start()
        return True

    # 파이썬 -> 화면
    def _push(self, fn, data=None):
        if not self._main:
            return
        try:
            payload = json.dumps(data, ensure_ascii=False)
            self._main.evaluate_js(f"window.{fn} && window.{fn}({payload})")
        except Exception as e:
            log(f"화면 갱신 실패: {e}")

    def _fill_from_cache(self, game):
        """최근(30분 이내) 조회한 사람은 다시 조회하지 않고 재사용 (픽창 -> 인게임 넘어갈 때 빠르게)"""
        missing = []
        for p in game["players"]:
            if p.get("hidden"):
                continue
            c = self._cache.get(norm(p["name"]))
            if c and time.time() - c["t"] < 1800:
                p.update({"mmr": c["mmr"], "rank": c["rank"], "tier": c.get("tier", ""), "found": c["found"]})
            else:
                missing.append(p)
        return missing

    def _lookup_game(self, game, force=False):
        with self._game_lock:
            if force:
                for p in game["players"]:
                    self._cache.pop(norm(p["name"]), None)
            missing = self._fill_from_cache(game)
            if missing:
                self._push("onGameLoading", game)
            try:
                if missing:
                    results = self._site.lookup([p["name"] for p in missing])
                    for r in results:
                        self._cache[norm(r["name"])] = {"mmr": r.get("mmr"), "rank": r.get("rank", ""), "tier": r.get("tier", ""),
                                                        "found": r.get("found", False), "t": time.time()}
                    self._fill_from_cache(game)
                game["error"] = ""
            except Exception as e:
                if str(e) != SITE_DOWN_MSG:
                    log(traceback.format_exc())
                game["error"] = str(e)
            for p in game["players"]:
                if not p.get("hidden"):
                    p["pro"] = PROS.get(p["name"])
            self._game = game
            self._push("onGameResult", game)

    def _read_any(self):
        """인게임이 우선, 아니면 픽창"""
        try:
            g = read_game()
            if g:
                return g
        except Exception:
            pass
        try:
            g = self._lcu.read_champ_select()
            if g and self._my:
                rec = self._my.champ_record()
                ids = [b["id"] for b in g.get("bench", [])] + ([g["my_champ"]["id"]] if g.get("my_champ") else [])
                g["records"] = {str(i): rec.get(i, [0, 0]) for i in ids}
                g["tips"] = self._my.champ_tips(ids, self._lcu.roles)
            return g
        except Exception as e:
            if not isinstance(e, ConnectionError):
                self._lcu.diag(f"픽창 읽기 오류: {type(e).__name__}: {e}")
            return None

    def game_loop(self):
        last_key, last_champs, active = None, None, False
        while True:
            game = self._read_any()
            if game:
                key = (game["phase"],) + tuple(sorted(norm(p["name"]) for p in game["players"]))
                champs = tuple(p["champ"] for p in game["players"]) + \
                    tuple(b["id"] for b in game.get("bench", [])) + ((game.get("my_champ") or {}).get("id"),)
                if key != last_key:
                    last_key, last_champs, active = key, champs, True
                    self._game = game
                    self._lookup_game(game)
                elif champs != last_champs and self._game:
                    # 픽창에서 챔피언만 바뀐 경우 -> 다시 조회 없이 화면만 갱신
                    last_champs = champs
                    by = {norm(p["name"]): p["champ"] for p in game["players"]}
                    for p in self._game["players"]:
                        p["champ"] = by.get(norm(p["name"]), p["champ"])
                    for k in ("bench", "bench_enabled", "my_champ", "records", "tips"):
                        self._game[k] = game.get(k)
                    self._push("onGameResult", self._game)
            elif active:
                was_ingame = bool(last_key) and last_key[0] == "ingame"
                active, last_key = False, None
                self._push("onGameEnd", self._game)
                if was_ingame and self._my:
                    threading.Thread(target=self._my.after_game, daemon=True).start()
            time.sleep(POLL_SECONDS)


# ---------------------------------------------------------------- 아이콘 (윈도우 전용)
ICON_FILE = os.path.join(RES_DIR, "icon.ico")
WINDOW_TITLE = "증바람 MMR"


def set_app_id():
    """작업표시줄에서 파이썬 아이콘 대신 이 앱 아이콘으로 묶이게"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("JeungBaram.MMR")
    except Exception as e:
        log(f"앱 ID 설정 실패: {e}")


def apply_window_icon():
    """창 제목줄 + 작업표시줄 아이콘을 렉돌 아이콘으로"""
    if os.name != "nt" or not os.path.exists(ICON_FILE):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
        hwnd = None
        for _ in range(50):  # 창이 뜰 때까지 최대 10초 대기
            hwnd = user32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                break
            time.sleep(0.2)
        if not hwnd:
            return
        small = user32.LoadImageW(None, ICON_FILE, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        big = user32.LoadImageW(None, ICON_FILE, IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, 0, small)
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, 1, big)
    except Exception as e:
        log(f"아이콘 적용 실패: {e}")


def _user32():
    import ctypes
    u = ctypes.windll.user32
    u.FindWindowW.restype = ctypes.c_void_p
    u.MonitorFromPoint.restype = ctypes.c_void_p
    return u, ctypes


def point_on_screen(x, y):
    """그 좌표가 지금 연결된 모니터 안에 있는지"""
    if os.name != "nt":
        return True
    try:
        u, ctypes = _user32()

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        u.MonitorFromPoint.argtypes = [POINT, ctypes.c_uint]
        return bool(u.MonitorFromPoint(POINT(int(x), int(y)), 0))  # 0 = 모니터 밖이면 NULL
    except Exception as e:
        log(f"화면 위치 확인 실패: {e}")
        return True


def _find_main_window():
    if os.name != "nt":
        return False
    try:
        u, ctypes = _user32()
        return bool(u.FindWindowW(None, WINDOW_TITLE))
    except Exception:
        return False


def bring_existing_to_front():
    """이미 켜져 있으면 그 창을 화면 안으로 꺼내서 앞으로. 성공하면 True"""
    if os.name != "nt":
        return False
    try:
        u, ctypes = _user32()
        hwnd = u.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False
        hwnd = ctypes.c_void_p(hwnd)

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

        u.ShowWindow(hwnd, 9)  # 최소화돼 있으면 복원
        rc = RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rc))
        if not point_on_screen((rc.l + rc.r) // 2, rc.t + 15):
            u.SetWindowPos(hwnd, None, 120, 120, 0, 0, 0x0001 | 0x0004)  # 크기 유지, 화면 안으로 이동
        u.SetForegroundWindow(hwnd)
        return True
    except Exception as e:
        log(f"기존 창 꺼내기 실패: {e}")
        return False


# ---------------------------------------------------------------- 자동 업데이트
def _clean_env():
    """exe에서 다른 exe를 실행할 때, 실행기 내부 설정이 넘어가지 않게 정리 (PyInstaller 권장 방식)"""
    env = {k: v for k, v in os.environ.items() if not (k.startswith("_PYI") or k.startswith("_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _proc_path(pid):
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        k.CloseHandle(h)


def _pid_alive(pid):
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k.WaitForSingleObject(h, 0) == 0x102  # 아직 실행 중
    finally:
        k.CloseHandle(h)


def run_update_mode():
    """'JeungbaramMMR_new.exe --apply-update 대상경로 pid목록 restart' 로 실행됐을 때: 교체만 하고 끝"""
    if "--apply-update" not in sys.argv:
        return False
    import shutil
    import subprocess
    i = sys.argv.index("--apply-update")
    target = sys.argv[i + 1]
    pids = [int(x) for x in sys.argv[i + 2].split(",") if x.strip()]
    mode = sys.argv[i + 3] if len(sys.argv) > i + 3 else "norestart"
    restart = mode in ("restart", "restart-watch")
    deadline = time.time() + 60
    while time.time() < deadline and any(_pid_alive(p) for p in pids):
        time.sleep(0.3)
    ok, err = False, ""
    for _ in range(60):
        try:
            shutil.copyfile(sys.executable, target)
            ok = True
            break
        except Exception as e:
            err = str(e)
            time.sleep(0.5)
    log("업데이트 교체 성공" if ok else f"업데이트 교체 실패: {err}")
    if restart:
        try:
            subprocess.Popen([target] + (["--watch"] if mode == "restart-watch" else []),
                             cwd=os.path.dirname(target), env=_clean_env(), close_fds=True,
                             creationflags=0x00000008 | 0x00000200)
        except Exception as e:
            log(f"다시 켜기 실패: {e}")
    return True


def cleanup_old_update():
    """교체가 끝난 뒤 남은 새 버전 파일 정리 (교체 모드로 실행 중일 때는 제외)"""
    f = os.path.join(DATA_DIR, "update", "JeungbaramMMR_new.exe")
    if FROZEN and os.path.exists(f) and os.path.abspath(sys.executable).lower() != os.path.abspath(f).lower():
        try:
            os.remove(f)
        except Exception:
            pass


def _web_ctx():
    """인터넷(깃허브) 접속용 인증서 설정. exe에서는 윈도우 인증서를 다 못 읽는 경우가 있어 certifi 목록을 함께 사용"""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception as e:
        log(f"certifi 인증서 불러오기 실패: {e}")
    return ctx


def _web_open(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout, context=_web_ctx())


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


class Updater:
    """깃허브 릴리스에 새 버전이 올라오면 내려받아 두고, '지금 업데이트' 또는 앱 종료 때 교체"""

    def __init__(self, api):
        self.api = api
        self.ready = None      # 내려받은 새 exe 경로
        self.latest = None
        self._lock = threading.Lock()

    def check(self):
        if not GITHUB_REPO:
            return None
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "JeungbaramMMR"})
        with _web_open(req, 10) as r:
            rel = json.loads(r.read().decode("utf-8"))
        tag = rel.get("tag_name", "")
        if APP_VERSION != "dev" and _ver_tuple(tag) <= _ver_tuple(APP_VERSION):
            return None
        asset = next((a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".exe")), None)
        if not asset:
            return None
        return tag, asset["browser_download_url"], rel.get("html_url", "")

    def download(self, url):
        folder = os.path.join(DATA_DIR, "update")
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, "JeungbaramMMR_new.exe")
        part = dst + ".part"
        req = urllib.request.Request(url, headers={"User-Agent": "JeungbaramMMR"})
        with _web_open(req, 60) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
        if os.path.getsize(part) < 1_000_000:  # 너무 작으면 잘못 받은 것
            raise RuntimeError("업데이트 파일이 올바르지 않아요")
        os.replace(part, dst)
        return dst

    def run_once(self):
        """새 버전이 있으면 받아두고 알림. 결과: 'new:버전' / 'latest' / 'error:내용'"""
        with self._lock:
            try:
                found = self.check()
                if not found:
                    return "latest"
                tag, url, page = found
                if found[0] != self.latest or not (self.ready and os.path.exists(self.ready)):
                    self.api._push("onUpdateDownloading", {"version": tag})
                    if FROZEN:
                        self.ready = self.download(url)
                    self.latest = tag
                w = getattr(self.api, "_watcher", None)
                if FROZEN and self.ready and w and w.is_hidden():
                    log(f"숨은 상태라 새 버전 {tag} 조용히 적용")
                    self.apply_now(watch=True)
                self.api._push("onUpdateReady", {"version": tag, "auto": FROZEN, "page": page})
                return "new:" + tag
            except Exception as e:
                log(f"업데이트 확인 실패: {e}")
                return f"error:{e}"

    def loop(self):
        time.sleep(5)
        while True:
            self.run_once()
            time.sleep(UPDATE_CHECK_HOURS * 3600)

    def _swap(self, restart, watch=False):
        """새로 받은 exe를 '교체 모드'로 실행 -> 이 앱이 꺼지길 기다렸다가 자기 자신을 기존 exe 자리에 복사"""
        if not (FROZEN and self.ready and os.path.exists(self.ready)):
            return False
        import subprocess
        pids = [os.getpid()]
        try:
            if _proc_path(os.getppid()).lower() == sys.executable.lower():  # exe 바깥 실행기도 기다림
                pids.append(os.getppid())
        except Exception:
            pass
        args = [self.ready, "--apply-update", sys.executable, ",".join(map(str, pids)),
                ("restart-watch" if watch else "restart") if restart else "norestart"]
        subprocess.Popen(args, env=_clean_env(), close_fds=True,
                         creationflags=0x00000008 | 0x00000200)  # 앱과 분리해서 실행
        log(f"업데이트 교체 시작 (재시작={restart})")
        return True

    def apply_now(self, watch=False):
        if self._swap(restart=True, watch=watch):
            os._exit(0)
        return False

    def apply_on_exit(self):
        try:
            self._swap(restart=False)
        except Exception as e:
            log(f"업데이트 적용 실패: {e}")


# ---------------------------------------------------------------- 롤 감시 모드
START_HIDDEN = "--watch" in sys.argv
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "JeungbaramMMR"


def set_autostart(on):
    """윈도우 시작 시 숨은 상태(--watch)로 실행되게 등록/해제 (관리자 권한 필요 없음)"""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --watch')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


def lol_running():
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LeagueClientUx.exe", "/NH"],
                             capture_output=True, timeout=5, creationflags=0x08000000).stdout
        return b"LeagueClientUx.exe" in out
    except Exception:
        return False


class Watcher:
    """롤 클라이언트가 켜지면 창을 띄우고, 꺼지면 숨김 (감시 모드일 때만)"""

    def __init__(self, store, win):
        self.store, self.win = store, win
        self.hidden = START_HIDDEN
        self.quitting = False

    def enabled(self):
        return bool(self.store.data.get("watch_mode")) and FROZEN

    def is_hidden(self):
        return self.enabled() and self.hidden

    def show(self):
        try:
            self.win.show()
            self.win.restore()
        except Exception as e:
            log(f"창 보이기 실패: {e}")
        self.hidden = False

    def hide(self):
        try:
            self.win.hide()
        except Exception as e:
            log(f"창 숨기기 실패: {e}")
        self.hidden = True

    def loop(self):
        was = None
        while True:
            if self.enabled():
                now = lol_running()
                if now and was is not True and self.hidden:
                    self.show()          # 롤이 켜짐 -> 창 띄우기
                elif not now and was is True and not self.hidden:
                    self.hide()          # 롤이 꺼짐 -> 숨기기
                was = now
            time.sleep(5)


# ---------------------------------------------------------------- 실행
def main():
    if run_update_mode():
        return
    if START_HIDDEN:
        if _find_main_window():   # 이미 켜져 있으면 감시용으로 또 켜지 않음
            return
    elif bring_existing_to_front():
        return
    cleanup_old_update()
    set_app_id()
    store = Store()
    site = SiteLookup()
    api = Api(store, site)
    updater = Updater(api)
    api._updater = updater
    api._my = MyMmr(api, store, site, api._lcu)

    win = store.data.get("window") or {}
    # 저장된 위치가 지금 화면 밖이면(모니터 분리 등) 기본 위치로
    if win.get("x") is not None and not point_on_screen(win["x"] + win.get("w", 440) // 2, win.get("y", 0) + 15):
        log(f"저장된 창 위치가 화면 밖이라 기본 위치로 열어요: {win}")
        win = {"w": win.get("w", 440), "h": win.get("h", 680)}
    main_win = webview.create_window(
        WINDOW_TITLE,
        url=os.path.join(RES_DIR, "ui.html"),
        js_api=api,
        width=win.get("w", 440),
        height=win.get("h", 680),
        x=win.get("x"),
        y=win.get("y"),
        min_size=(360, 420),
        resizable=True,
        on_top=store.data.get("on_top", False),
        background_color="#14161c",
        hidden=START_HIDDEN,
    )
    site.window = webview.create_window("site", SITE_URL, hidden=True)
    api._main = main_win
    watcher = Watcher(store, main_win)
    api._watcher = watcher
    if watcher.enabled():
        try:
            set_autostart(True)   # exe를 옮겼을 수도 있어서 실행할 때마다 경로 갱신
        except Exception as e:
            log(f"자동 실행 등록 실패: {e}")

    def on_closing():
        try:
            if not watcher.hidden:
                store.data["window"] = {"x": main_win.x, "y": main_win.y,
                                        "w": main_win.width, "h": main_win.height}
                store.save()
        except Exception as e:
            log(f"창 위치 저장 실패: {e}")
        if watcher.enabled() and not watcher.quitting:
            watcher.hide()      # 감시 모드에서는 X를 눌러도 숨기기만
            return False

    def on_closed():
        updater.apply_on_exit()   # 받아둔 새 버전이 있으면 종료하면서 교체
        os._exit(0)  # 숨겨진 조회 창까지 같이 종료

    main_win.events.closing += on_closing
    main_win.events.closed += on_closed

    def background():
        threading.Thread(target=apply_window_icon, daemon=True).start()
        threading.Thread(target=api.game_loop, daemon=True).start()
        threading.Thread(target=updater.loop, daemon=True).start()
        threading.Thread(target=api._my.loop, daemon=True).start()
        threading.Thread(target=api._my.watch_client, daemon=True).start()
        threading.Thread(target=watcher.loop, daemon=True).start()

    webview.start(background)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log(traceback.format_exc())
        raise
