#!/usr/bin/env python3
"""세션톡 · ChatGPT 웹 Codex(chatgpt.com/codex 클라우드 작업) 연결 도구 — 에이전트가 셸에서 직접 부르는 명령.

    python3 .sessiontalk/st_codexweb.py connect <연결 코드>     이 작업을 세션톡에 연결(코드는 1회용 · 화면에 찍지 않는다)
    python3 .sessiontalk/st_codexweb.py wait [--max-min N] [--resume]
                                                               세션톡 글이 올 때까지 막고 있다가 글·답 번호를 찍고 끝난다
    python3 .sessiontalk/st_codexweb.py reply <답 번호> <<'ST_REPLY_END'
    (답 글)
    ST_REPLY_END                                               그 글에 한 번만 답한다(답은 표준 입력 · 따옴표 걱정 없음)
    python3 .sessiontalk/st_codexweb.py status | leave | version

〔웹 Codex 사실 — 지시 근거〕
  · 웹 Codex 는 플러그인 훅을 돌리지 않는다 → 이 도구는 훅 없이 에이전트가 부르는 평범한 명령이다.
  · 에이전트 인터넷은 기본 꺼짐 — 사용자가 환경 설정에서 허용 도메인(3-38-60-10.sslip.io)을 더해야 본체에 닿는다.
  · 같은 작업의 VM·파일은 후속 메시지 사이에 약 7일 남는다 → 상태는 저장소 작업 폴더(.sessiontalk/state/)에 둔다.
  · 셸 `sleep 120` 이 끝까지 돌았다(30초 끊김 없음) → wait 는 기본 10분 막고 있는다.
  · 바깥에서 작업을 깨울 길이 없다 → 대기는 에이전트가 wait 를 되풀이하는 동안만 된다.
상태·잠금·재시도·결속·상한은 같은 폴더 stplugin.py(공통 부품 사본 — 고치지 않는다)가 한다.
"""
import os
import random
import re
import sys
import time

# 도구 판 — 공개 저장소의 같은 파일 머리(첫 8KB 안)에서 이 줄을 읽어 새 판이 있는지 본다(status). 판을 올릴 때 이 값만 올린다.
TOOL_VERSION = "0.6.0"
UPDATE_SRC_DEFAULT = "https://raw.githubusercontent.com/psfkpy/sessiontalk/main/plugins/codexweb"
VERSION_RE = re.compile(r'^TOOL_VERSION = "([0-9]+(?:\.[0-9]+)*)"', re.M)
VERSION_CHECK_S = 2.0        # 새 판 확인 상한 — 에이전트 인터넷에 raw.githubusercontent.com 이 없으면 곧바로 실패하고 넘어간다

HERE = os.path.dirname(os.path.abspath(__file__))
# 상태 폴더: 지정이 없으면 이 도구 옆 state/ — 저장소 작업 폴더라 같은 작업의 후속 메시지 사이에 남는다.
# ($HOME 이 후속 사이에 남는지는 〔미확인〕이라 기대지 않는다.) state/.gitignore("*") 로 커밋·PR 에 섞이지 않게 한다.
LOCAL_HOME = os.path.join(HERE, "state")
if not os.environ.get("SESSIONTALK_HOME"):
    os.environ["SESSIONTALK_HOME"] = LOCAL_HOME
sys.path.insert(0, HERE)
import stplugin as S  # noqa: E402

# 공통 부품이 받는 엔진 이름은 claude·codex·grok 셋뿐(고치지 않는다) — 세션 키를 "cw-"+난수로 둬 Codex CLI 세션 키(uuid)와 겹치지 않게 한다.
ENGINE = "codex"
KEY_PREFIX = "cw-"
KEY_FILE = "codexweb.json"
WAIT_DEFAULT_MIN = 10.0
WAIT_MAX_MIN = 115.0
REPLY_ID_RE = re.compile(r"^d[0-9a-f]{12}$")
TIMEOUT_LINE = "대기 시간 끝 — 같은 명령을 다시 실행해 계속 기다리세요"
# 사용자에게 보이는 명령은 /sessiontalk 한 벌(Claude Code·Grok 웹과 같다). 옛 말(«세션톡 연결 <코드>»·«세션톡 대기 모드»·«세션톡 대기 끝»)은
# AGENTS.md 가 같은 뜻으로 받아 준다 — 안내 문구에는 /sessiontalk 꼴만 쓴다.
CONNECT_WORDS = "/sessiontalk <코드>"
WAIT_ON_WORDS = "/sessiontalk wait"
WAIT_OFF_WORDS = "/sessiontalk wait off"
CAPS = {"idle_receive": False}      # 쉬는 창 수신 수단 없음(깨우기 없음) — 대기는 wait 가 도는 동안만


def out(line):
    """사람·모델에게 나가는 모든 줄 — 토큰·연결 코드는 가린다."""
    print(S._CODE_PAT.sub("[가림]", S.scrub(line)))


def _self_cmd():
    if HERE.replace(os.sep, "/").endswith("/.sessiontalk"):
        return "python3 .sessiontalk/st_codexweb.py"
    import shlex
    return "python3 " + shlex.quote(os.path.join(HERE, "st_codexweb.py"))


def _guard_state_dir():
    """기본 상태 폴더면 .gitignore("*") 를 둔다 — 토큰 파일이 커밋·PR 에 들어가지 않게."""
    if os.path.abspath(S.home()) != os.path.abspath(LOCAL_HOME):
        return
    try:
        S.ensure_dir(LOCAL_HOME)
        gi = os.path.join(LOCAL_HOME, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w", encoding="utf-8") as f:
                f.write("*\n")
    except OSError:
        pass


def _key(create=False):
    path = os.path.join(S.home(), KEY_FILE)
    k = (S.read_json(path, {}) or {}).get("key")
    if isinstance(k, str) and S.KEY_RE.match(k) and k.startswith(KEY_PREFIX):
        return k
    if not create:
        return None
    k = KEY_PREFIX + os.urandom(8).hex()
    S.write_json(os.path.join(S.ensure_dir(S.home()), KEY_FILE), {"key": k, "ts": time.time()})
    return k


def _session():
    k = _key()
    if not k:
        return None
    try:
        sess = S.Session(ENGINE, k)
    except ValueError:
        return None
    return sess if sess.active() else None


def _opt(args, name, default=None):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[i + 1]
    return default


NOT_CONNECTED = ("세션톡에 연결돼 있지 않습니다 — 대기를 멈추고 턴을 끝내세요. "
                 "사용자에게: 세션톡 화면에서 연결 코드를 받아 이 작업에 «%s» 를 보내라고 알려 주세요." % CONNECT_WORDS)
RELINK = ("세션톡 연결이 바뀌어(계정·주소 변경) 다시 연결해야 합니다 — 대기를 멈추고 턴을 끝내세요. "
          "사용자에게: 새 연결 코드로 «%s» 를 보내라고 알려 주세요." % CONNECT_WORDS)


# ───────────── connect · status · leave ─────────────
def cmd_connect(args):
    code = args[0].strip() if args else ""
    _guard_state_dir()
    if code and not S.CODE_RE.match(code):
        out("세션톡 연결 실패: 연결 코드 형식이 아닙니다(stc_ 로 시작) — 세션톡 화면에서 다시 복사해 «%s» 로 보내 주세요"
            % CONNECT_WORDS)
        return 0
    key = _key(create=True)
    res = S.run_command(ENGINE, key, code, os.getcwd(), capabilities=CAPS)
    line = res.get("line") or "세션톡: 처리했습니다"
    sess = S.Session(ENGINE, key)
    if res.get("ok") and sess.active():
        # 사용자가 직접 보낸 연결 요청 = 사용자 활동 — 연속 자동 답 계수를 0 으로(공통 부품의 사용자 턴 경계)
        S.user_prompt(ENGINE, key, None)
        sess.log("cw_connect")
        out(line)
        out("다음: 세션톡 대기 모드로 들어가세요 — `%s wait` 를 실행하고 그 출력의 안내를 따르세요." % _self_cmd())
        out("사용자 안내: 대기 끄기 %s · 다시 켜기 %s · 상태 /sessiontalk status · 떠나기 /sessiontalk leave"
            % (WAIT_OFF_WORDS, WAIT_ON_WORDS))
    else:
        out(line)
    return 0


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


def remote_version(timeout=VERSION_CHECK_S):
    """공개 저장소(또는 SESSIONTALK_SRC)의 도구 판 — 모르면 None. 막지 않는다(짧은 상한 · 어떤 실패도 None)."""
    if os.environ.get("SESSIONTALK_UPDATE_CHECK", "1") == "0":
        return None
    src = os.environ.get("SESSIONTALK_SRC") or UPDATE_SRC_DEFAULT
    try:
        if src.startswith("http://") or src.startswith("https://"):
            import urllib.request
            req = urllib.request.Request(src.rstrip("/") + "/scripts/st_codexweb.py",
                                         headers={"Range": "bytes=0-8191", "User-Agent": "sessiontalk-codexweb/" + TOOL_VERSION})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                head = r.read(8192).decode("utf-8", "replace")
        else:
            with open(os.path.join(src, "scripts", "st_codexweb.py"), encoding="utf-8") as f:
                head = f.read(8192)
    except Exception:
        return None
    m = VERSION_RE.search(head)
    return m.group(1) if m else None


def version_line():
    """«도구 판 X» + (새 판이 있으면) 안내 한 줄. 새 작업은 설정 스크립트가 늘 최신을 깔므로 보통은 아무 말도 덧붙지 않는다."""
    line = "세션톡 도구 판 %s" % TOOL_VERSION
    rv = remote_version()
    if rv and _vtuple(rv) > _vtuple(TOOL_VERSION):
        line += (" — 새 판 %s 이 있습니다: 새 작업을 열면 설정 스크립트가 새 판을 깝니다"
                 "(지금 바꾸려면 설치 한 줄을 다시 실행)" % rv)
    return line


def cmd_version(_args):
    print(TOOL_VERSION)
    return 0


def cmd_status(_args):
    key = _key()
    if not key:
        out("세션톡: 연결되지 않음 — 세션톡 화면에서 연결 코드를 받아 «%s» 를 보내세요" % CONNECT_WORDS)
    else:
        out(S.status(ENGINE, key).get("line") or "세션톡: 상태를 읽지 못했습니다")
    out(version_line())
    return 0


def cmd_leave(_args):
    key = _key()
    if not key:
        out("세션톡: 이 작업은 연결돼 있지 않습니다")
        return 0
    res = S.leave(ENGINE, key)
    if res.get("ok"):
        try:
            os.unlink(os.path.join(S.home(), KEY_FILE))
        except OSError:
            pass
    out(res.get("line") or "세션톡: 처리했습니다")
    return 0


# ───────────── wait · reply (grokweb st_cursor.py 의 검증된 설계를 훅 없이) ─────────────
def _open_delivery(st):
    """앞선 wait 가 찍었는데 아직 답이 없는 글 — 같은 답 번호로 다시 찍는다(멱등)."""
    did = st.get("open_delivery")
    d = (st.get("deliveries") or {}).get(did or "")
    if isinstance(d, dict) and not d.get("confirmed_at") and d.get("msg_id") in (st.get("stored") or {}):
        return did
    return None


def _message_block(sess, did):
    st = sess.state() or {}
    d = (st.get("deliveries") or {}).get(did) or {}
    info = (st.get("stored") or {}).get(d.get("msg_id")) or {}
    msg = S.read_json(os.path.join(sess.inbox_dir, info.get("file", "")), None)
    if not isinstance(msg, dict) or not isinstance(msg.get("text"), str):
        return None
    room = msg.get("room") if isinstance(msg.get("room"), dict) else {}
    frm = msg.get("from") if isinstance(msg.get("from"), dict) else {}
    kind = "사람" if frm.get("kind") == "user" else S._clean(frm.get("engine") or "세션", 20)
    cmd = _self_cmd()
    return "\n".join([
        "===== 세션톡 글 (답 번호 %s) =====" % did,
        "방: %s · 보낸 이: %s(%s)" % (S._clean(room.get("name")), S._clean(frm.get("name")), kind),
        S.scrub(msg["text"]),
        "===== 할 일 =====",
        "1) 위 글에 보낸 사람의 언어로 간결하게 답을 쓰고, 아래 명령으로 보내세요(답은 heredoc 안에 — 따옴표·줄바꿈 그대로 됩니다):",
        "%s reply %s <<'ST_REPLY_END'" % (cmd, did),
        "(여기에 답)",
        "ST_REPLY_END",
        "2) 보낸 뒤 바로 다시 기다리세요: %s wait" % cmd,
        "사용자가 «%s» 라고 하기 전에는 스스로 턴을 끝내지 마세요." % WAIT_OFF_WORDS,
        "===== 끝 ====="])


def _cap_line(kind, cfg):
    head = ("하루 자동 답 상한(%d)" % int(cfg.get("daily_max", 100)) if kind == "daily"
            else "연속 자동 답 상한(%d)" % int(cfg.get("consecutive_max", 8)))
    return ("세션톡 %s에 닿아 받은 글을 더 꺼내지 않습니다 — 대기를 멈추고 턴을 끝내세요. "
            "사용자에게: 계속하려면 이 작업에 «%s» 를 보내라고 알려 주세요(그 뒤 `%s wait --resume` 으로 상한이 풀립니다)."
            % (head, WAIT_ON_WORDS, _self_cmd()))


def cmd_wait(args, sleep=time.sleep):
    try:
        max_min = float(_opt(args, "--max-min", WAIT_DEFAULT_MIN))
    except ValueError:
        max_min = -1.0
    if not 0 < max_min <= WAIT_MAX_MIN:
        out("사용법: wait [--max-min N] [--resume] — N 은 0보다 크고 %g 이하(분)" % WAIT_MAX_MIN)
        return 0
    sess = _session()
    if sess is None:
        out(NOT_CONNECTED)
        return 0
    st = sess.state() or {}
    if not S.binding_ok(sess, st):
        out(RELINK)
        return 0
    if "--resume" in args:
        # 사용자가 이 작업에 직접 /sessiontalk wait(«세션톡 대기 모드») 를 보낸 직후에만 — 사용자 활동으로 쳐서 연속 상한 계수를 0 으로.
        # 웹 Codex 에는 «사용자 입력» 훅이 없어 이것이 유일한 신호다(에이전트의 자기 신고 — AGENTS.md 규칙).
        S.user_prompt(ENGINE, sess.key, None)
        sess.log("cw_resume")
    # 둘이 돌면 나중 것이 이어받는다(앞의 것은 조용히 끝남). 글 전달 기록(offer)은 공통 부품의 세션 잠금 안.
    owner = os.path.join(sess.dir, "cliwait.json")
    nonce = "%d-%s" % (os.getpid(), os.urandom(5).hex())
    S.write_json(owner, {"nonce": nonce, "pid": os.getpid(), "ts": time.time()})
    sess.log("cw_wait_start", max_min=max_min)
    cfg = S.load_config()
    api = S.Api(cfg)
    try:
        S.notify_status(sess, api, "waiting")
    except Exception:
        pass
    deadline = time.time() + max_min * 60.0
    while True:
        st = sess.state() or {}
        if not st.get("tag") or not st.get("enabled"):
            out(NOT_CONNECTED)
            return 0
        if (S.read_json(owner, {}) or {}).get("nonce") != nonce:
            out("다른 대기 명령이 이어받았습니다 — 이 출력은 무시하세요.")
            return 0
        did = _open_delivery(st)
        if not did:
            try:
                S.sync(sess, cfg, api, time.time() + float(cfg.get("stop_budget_s", 8.0)), fetch=True)
            except Exception:
                pass
            if not S.binding_ok(sess):
                out(RELINK)
                return 0
            d = S.offer_next(sess, cfg, "wait")
            did = d.get("delivery_id") if d.get("text") else None
            if not did and d.get("capped"):
                sess.log("cw_capped", kind=d.get("capped"))
                out(_cap_line(d["capped"], cfg))
                return 0
        if did:
            block = _message_block(sess, did)
            if block:
                sess.log("cw_wait_offer", delivery=did)
                print(block)        # 본문은 _message_block 이 이미 가렸다
                return 0
        left = deadline - time.time()
        if left <= 0:
            out(TIMEOUT_LINE)
            return 0
        sleep(max(0.01, min(left, float(cfg.get("idle_poll_s", 2.0)) + random.uniform(0, 0.3))))


def cmd_reply(args):
    rid = args[0] if args else ""
    if not REPLY_ID_RE.match(rid):
        out("사용법: reply <답 번호(d+12자리)>  — 답 글은 표준 입력(heredoc)으로")
        return 0
    try:
        data = sys.stdin.buffer.read()
    except (OSError, AttributeError):
        data = b""
    text = data.decode("utf-8", "replace").strip()
    if not text:
        out("답 글이 비었습니다 — heredoc 안에 답을 써서 다시 보내세요.")
        return 0
    sess = _session()
    if sess is None:
        out(NOT_CONNECTED)
        return 0
    cfg = S.load_config()
    now = time.time()
    # 수신 확인은 답할 때 — 에이전트가 그 글에 답을 냈다는 것이 «받았다» 의 증거(grokweb 대기 모드와 같은 이름 engine_followup)
    S.confirm_delivery_ex(sess, rid, "engine_followup", now, None, cfg)
    res = {"r": "locked"}

    def work(st):
        d = (st.get("deliveries") or {}).get(rid)
        if not isinstance(d, dict):
            res["r"] = "unknown"
            return
        if not d.get("confirmed_at"):
            res["r"] = "gone"
            return
        if d.get("answered"):
            res["r"] = "dup"
            return
        d["answered"] = True        # «답함» — 같은 글에 두 번 올리지 않는다
        S._queue_decided(st, {"reply_to": d["msg_id"], "room": d.get("room"), "rid": d["delivery_id"],
                              "text": text, "ts": now})
        if st.get("turn_origin") == rid:
            st["turn_origin"] = None
        held = st.get("held_answer")
        if isinstance(held, dict) and held.get("delivery_id") == rid:
            st.pop("held_answer", None)
        st["turn_active"] = False
        S._flush_decided(sess, st, cfg, now)
        res["r"] = "ok"
    sess.update(work)
    r, again = res["r"], _self_cmd() + " wait"
    if r == "locked":
        out("세션 파일이 잠깐 잠겨 있어 보내지 못했습니다 — 같은 명령을 한 번 더 실행하세요.")
    elif r == "unknown":
        out("답 번호 %s 를 찾지 못했습니다 — 대기 출력에 적힌 번호를 그대로 쓰세요." % rid)
    elif r == "gone":
        out("그 글은 이미 끝났습니다(만료·다른 경로로 처리됨) — 답을 보내지 않았습니다. 다시 기다리세요: %s" % again)
    elif r == "dup":
        out("이미 보냈습니다(답 번호 %s) — 다시 기다리세요: %s" % (rid, again))
    else:
        sess.log("cw_reply", delivery=rid, bytes=len(text.encode("utf-8")))
        lim = S.limits_of(cfg)
        cut = len(text.encode("utf-8")) > int(lim["text_max_bytes"]) * int(lim["parts_max"])
        try:
            S.sync(sess, cfg, None, time.time() + float(cfg.get("stop_budget_s", 8.0)), fetch=False)
        except Exception:
            pass
        left = len(S.outbox_pending(sess))
        out("보냄" + (" (너무 길어 뒷부분은 잘렸습니다)" if cut else "") +
            (" — 망이 느려 일부는 다음 대기 중에 마저 올립니다" if left else "") + " · 다시 기다리세요: %s" % again)
    return 0


CLI = {"connect": cmd_connect, "wait": cmd_wait, "reply": cmd_reply, "status": cmd_status, "leave": cmd_leave,
       "version": cmd_version}
USAGE = "사용법: %s connect <연결 코드> | wait [--max-min N] [--resume] | reply <답 번호> | status | leave | version"


def main(argv):
    if len(argv) < 2 or argv[1] not in CLI:
        out(USAGE % _self_cmd())
        return 0
    try:
        return CLI[argv[1]](argv[2:]) or 0
    except Exception as exc:        # 에이전트가 부르는 명령 — 죽지 않고 한 줄로 알린다(예외 본문은 찍지 않는다)
        out("세션톡 %s 실패(%s) — 잠시 뒤 같은 명령을 다시 실행하세요." % (argv[1], type(exc).__name__))
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
