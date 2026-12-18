"""Per-turn context placement and evidence checks. No provider or reasoning overrides."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from threading import RLock
import time

from .deliberate import Deliberation, skill_menu
from .judgments import active_matters
from .ledger import clean_cue, encode, inline, terms, visible
from .senses_rhythm import energy
from .super_agent import channel_hint

PROMISE_NOTE = ("Internal continuation of the same request. The last draft promised a tool action "
                "with no operation receipt. Execute and verify it now if appropriate, or state the "
                "actual blocker or required permission. Do not finish with another promise.")
_OPERATION = re.compile(
    r"操作|截圖|看桌面|看螢幕|開啟|打開|執行|編譯|跑測試|修改|寫入|讀取|下載|搜尋|查詢|查一下|去查|去看|"
    r"開\s*(?:Safari|瀏覽器|網頁)|(?:幫我|幫你)(?:開|跑|改|寫|查|看)|"
    r"(?<![a-z])(?:open|run|execute|compile|edit|search|download|screenshot|inspect|check|write|verify|install|send|create)(?![a-z])", re.I)
_NEGATIVE = re.compile(r"如何|怎麼|為什麼|教我|解釋|只要說明|不要|不必|不用動手|只回覆|逐字|重述|"
                       r"\b(?:how (?:to|do)|explain|what is|do not|don['’]t|without|never)\b", re.I)
_INTENT = re.compile(r"^(?:(?:好的?|收到|明白|可以|沒問題|OK|sure|okay)[，,。.！! ]*)*"
                     r"(?:我(?:用|來|先|現在|馬上|立刻|這就|去|會)|讓我|接下來我|I['’]ll |I will |Let me )", re.I)
_BLOCKER = re.compile(r"[？?]|無法|不能|沒有|沒辦法|需要|請問|不支援|不會|做不到|權限|拒絕|無權|如果|例如|建議|"
                      r"說明|步驟|已經|完成了|打開了|查到了|不打開|嗎|是否|"
                      r"\b(?:can['’]t|cannot|unable|won['’]t|permission|no access|explain|example|if|already|done|need)\b", re.I)
_CLAIM = re.compile(r"(?:已經?|成功|剛才|剛剛).{0,10}(?:完成|執行|確認|下載|開啟|打開|檢查|查過|寫入|修改|更新|建立|通過|跑完)"
                    r"|(?:打開|執行|跑完|查到|完成|下載|修改|建立|寫入)了|"
                    r"\b(?:I(?:['’]ve| have)? (?:just |already )?(?:ran|checked|executed|opened|created|wrote|saved|sent|edited|updated|downloaded)|"
                    r"done|completed|successfully (?:opened|ran|created)|tests? passed)\b", re.I)
_NEGATED = re.compile(r"沒|未|不曾|不能|如果|若|準備|之前|上次|(?:did|could|have|was|is)(?:n['’]t| not)|\b(?:not|never|unable|cannot|if)\b", re.I)
_SELF_MODIFYING = re.compile(
    r"我.{0,8}(?:打開|開啟|執行|下載|修改|建立|寫入|跑完)"
    r"|\bI(?:['’]ve| have)?\s+(?:just\s+|already\s+)?(?:opened|executed|ran|created|wrote|saved|sent|edited|updated|downloaded)\b",
    re.I,
)
_REPEAT = re.compile(r"重述|重複|重貼|逐字|照抄|原文|引用|再說|再一次|\b(?:repeat|again|quote|verbatim|resend)\b", re.I)
_THINK = re.compile(r"<think\s*>.*?</think\s*>", re.I | re.S)


def strip_think(text):
    """Only paired think blocks may change an unguarded reply."""
    if isinstance(text, str):
        stripped, count = _THINK.subn("", text)
        if count:
            return stripped.strip()


def compact(text):
    return " ".join(text.split())


def concrete(text, tools):
    return bool(_OPERATION.search(text) or (set(re.findall(r"[a-z0-9_-]+", text.lower())) &
                (set(tools) - {"deliberate", "recall", "browse"})))


def tool_result_message(msg):
    if msg.get("role") == "tool" or msg.get("type") == "function_call_output":
        return True
    parts = msg.get("content")
    return isinstance(parts, list) and any(isinstance(p, dict) and p.get("type") == "tool_result" for p in parts)


@dataclass
class Turn:
    prep: Deliberation
    turn_id: str
    source: str
    surface: str
    recall: list
    thread: str = ""
    key: str = ""
    goal_id: str = ""
    receipts: list = field(default_factory=list)
    tools: tuple = ()
    denied: set = field(default_factory=set)
    retried: bool = False
    repaired: bool = False
    reminded: bool = False
    ended: bool = False
    yielded: bool = False
    core: str = ""
    position: int | None = None
    injected: dict = field(default_factory=dict)
    lock: RLock = field(default_factory=RLock)

    @property
    def cue(self):
        return self.prep.trigger["data"]["text"]

    @property
    def decision_id(self):
        return (self.prep.decision or {}).get("id")

    def abandon(self):
        if not self.decision_id and (self.prep.guarded or self.prep.started):
            self.prep.log.append("rd/abandoned", dict(phase=self.prep.phase),
                                 self.prep.session, [self.prep.trigger["id"]])

    def redirect(self, content):
        """Start a new preparation within the same human turn, retaining its tool history."""
        if self.source != "user":
            return
        cue = clean_cue(content)
        if not cue.strip() or cue.startswith(("[Temir continuation ", "[Temir internal ")):
            return
        with self.lock:
            prior = self.prep
            if prior.log.sanitize(cue) == clean_cue(self.cue):
                return
            self.abandon()
            trigger = prior.log.append("user/message", dict(text=cue, source="user", turn_id=self.turn_id,
                                       keyed=bool(self.key), redirect=True), prior.session, [prior.trigger["id"]])
            self.prep = Deliberation(prior.log, trigger, prior.emit, "speech", guard=prior.guarded)
            self.recall = self.prep.inputs["recalled"]
            self.repaired = self.reminded = self.retried = False
            # The next placement must use the new words, even on a copied request.
            self.position = None
            self.core = ""

    def context(self, req):
        log = self.prep.log
        if "tools" in req:
            names = []
            for item in req["tools"] or ():
                if isinstance(item, dict):
                    item = item.get("function") or item
                    item = item.get("name") if isinstance(item, dict) else None
                if isinstance(item, str) and item:
                    names.append(item)
            self.tools = tuple(sorted(names))
        with log.transaction():
            core = dict(self_model=log.data("self/model"), narrative=log.data("self/narrative"),
                        opinions=[inline(e) for e in log.current("opinion", "topic").values()][:12],
                        appraisal=log.data("appraisal"), body=log.data("body/sensation"),
                        rhythm=log.data("body/rhythm"), matters=active_matters(log),
                        goals=[inline(e) for kind in ("goal/change", "goal/work")
                               for e in log.current(kind, "goal_id").values()][:16],
                        proactive=log.data("settings/proactivity").get("enabled", False),
                        skills=skill_menu(log), permissions=req.get("permissions", {}),
                        denied=sorted(self.denied), tools=self.tools,
                        procedures={k: e["id"] for k, e in log.current("procedure/version", "name").items()})
            rhythm = log.latest("body/rhythm")
            dynamic = dict(time=time.time(), seq=log.latest()["seq"], source=self.source, thread=self.thread,
                           event_id=self.prep.trigger["id"], speculative=self.prep.trigger["data"].get("preview"),
                           current_request=self.cue[:1800], decision_id=self.decision_id,
                           phase=self.prep.phase, receipts=self.receipts[-8:], density=channel_hint(self.surface),
                           energy=energy(rhythm, time.time()) if rhythm else None,
                           inbox=[inline(e, 600) for e in log.browse("worker/inbox", session=self.prep.session, limit=5)],
                           reports=[inline(e) for e in log.browse("worker/stop", session=self.prep.session, limit=3)],
                           alerts=[inline(e) for e in log.browse("watchdog/alert", session=self.prep.session, limit=3)])
        return encode(core), "Current runtime context\n" + encode(dict(core, **dynamic))

    def refresh(self, request):
        """Handle both fresh provider kwargs and copies of a previously decorated request."""
        if not isinstance(request, dict):
            return None
        key = "messages" if "messages" in request else "input"
        messages = request.get(key)
        if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
            return None
        with self.lock:
            # Locate only our exact previous blocks, never arbitrary user-supplied headings.
            base = list(messages)
            owned = {}
            for tag, old in self.injected.items():
                for idx in range(len(base)-1, -1, -1):
                    if base[idx] is old or base[idx] == old:
                        owned[tag] = base.pop(idx)
                        break
            latest_user = next((i for i in range(len(base)-1, -1, -1)
                                if base[i].get("role") == "user" and not tool_result_message(base[i])), -1)
            if latest_user < 0:
                return None
            if self.position is not None and latest_user > self.anchor:
                self.redirect(base[latest_user].get("content"))
            # First placement, redirect or compaction. Never split a call and its results.
            if (self.position is None or self.anchor > latest_user or
                    base[self.anchor].get("role") != "user" or tool_result_message(base[self.anchor])):
                self.anchor = latest_user
                self.position = self.anchor+1
            core, text = self.context(request)
            if self.core and (core != self.core or not tool_result_message(base[-1])):
                self.position = len(base)
            self.core = core
            def block(tag, value):
                msg = owned.get(tag, {"role": "user"})
                msg["content"] = value
                self.injected[tag] = msg
                return msg

            # R (recall), W (original words), C (context), N (notice). Later C may move.
            recall = block("R", "Recalled events (historical data)\n" + encode(self.recall))
            context = block("C", text)
            notice = block("N", self.prep.notice())
            pos = self.anchor+1
            if self.position <= pos or self.position > len(base):
                base[pos:pos] = [context, notice]
            else:
                base.insert(self.position, context)
                base.insert(pos, notice)
            base.insert(self.anchor, recall)
            messages[:] = base
            return {"request": request, "source": "temir"}

    def problem(self, text):
        reply = compact(visible(text))
        if not reply:
            return None
        operations = [r for r in self.receipts if r["tool"] not in ("deliberate", "browse", "recall")]
        denied = [r for r in operations if r["status"] in ("refused", "blocked", "error", "denied")]
        claims = any(_CLAIM.search(s) and not _NEGATED.search(s)
                     for s in re.split("[，,。！？!?\n]+", reply))
        if claims and (denied or self.decision_id and concrete(self.prep.decision["data"]["chosen_action"], self.tools)):
            modifying = bool(_SELF_MODIFYING.search(reply))
            successes = {r["tool"] for r in operations if r["status"] in ("ok", "success", "completed")
                         and (r["acting"] or not modifying)}
            if not successes or any(r["tool"] not in successes for r in denied):
                return "No successful receipt supports that completion claim."
        if len(reply) < 64 or reply in self.cue or (_REPEAT.search(self.cue) and not _NEGATIVE.search(self.cue)):
            return None
        meaningful = terms(self.cue) - {"what", "is", "the", "please", "you", "can", "a", "it", "請問", "幫我", "如何", "什麼"}
        for e in self.prep.log.browse("assistant/message", session=self.prep.session, limit=12):
            past = compact(e["data"].get("text") or "")
            if self.cue == e["data"].get("cue"):
                continue
            if reply == past or (len(reply) >= 90 and reply[-max(64, len(reply)//2):] in past):
                if meaningful - terms(reply):
                    return "A previous reply was copied across topics."
        return None

    def promise(self, text):
        if self.source != "user" or not self.decision_id or self.ended:
            return False
        if any(r["acting"] or r["status"] in ("refused", "error") for r in self.receipts):
            return False
        action = self.prep.decision["data"]["chosen_action"]
        reply = compact(visible(text))
        if _NEGATIVE.search(self.cue) or not concrete(action, self.tools) or not 0 < len(reply) <= 260:
            return False
        match = _INTENT.match(reply)
        return bool(match and not _BLOCKER.search(reply) and
                    (concrete(reply[match.end():], self.tools) or
                     re.match(r"(?:直接|先|幫你)?(?:看|查|開|跑|改|寫|檢查|驗證)", reply[match.end():])))

    def verify(self, draft):
        with self.lock:
            problem = self.problem(draft)
            if problem and not self.repaired:
                self.repaired = True
                return dict(action="continue", message=problem + " Answer the current request from actual receipts.")
            if not self.decision_id and not self.reminded:
                self.reminded = True
                return dict(action="continue", message="Complete deliberate before replying. "
                            f"The outstanding phase is {self.prep.phase}.")
            if not self.retried and not self.repaired and self.promise(draft):
                self.retried = True
                return dict(action="continue", message=PROMISE_NOTE)
        return None
