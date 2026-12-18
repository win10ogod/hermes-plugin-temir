# hermes-plugin-temir

Temir is a standalone, MIT-licensed plugin for Hermes Agent 1.0.4+. A resident individual keeps a life history across sessions, prepares actions, compares predictions with outcomes and can revise its own procedures. Hermes supplies the model, permissions, messaging and isolated workers.

Python 3.11–3.14. The plugin has no third-party runtime dependencies. Its ledger uses JSONL and Python's SQLite bindings. All tools belong to the `temir` toolset.

## Install and try it

Copy this repository into the active Hermes profile's `plugins/temir/` directory. The directory should contain `plugin.yaml` and `__init__.py` directly. From the checkout, run the following checks and enable the plugin.

```sh
hermes plugins validate .
hermes plugins doctor .
hermes plugins enable temir
hermes temir status
```

Restart the client and enable the `temir` toolset in `hermes tools` if the profile restricts tools. Hermes's isolated plugin host skips CLI command registration. The CLI examples assume in-process discovery. The directory installation and the Python package entry point are alternative discovery paths. Use one per profile.

For a blank start, simply send the first message. To supply a starting point, run `/temir persona /path/to/persona.yaml` before the first turn, or set `TEMIR_PERSONA_FILE` or `plugins.entries.temir.settings.persona` to a file path. JSON also works.

```yaml
model: I enjoy comparing notes with other travelers.
narrative: |
  I grew up near a railway station.
  My first notebook was a collection of timetables.
```

The first initialization records version 1 of both texts and the five seed procedures. Persona files also accept descriptive keys such as `name`, `identity`, `personality` and `background`. Hermes provides safe YAML loading. Outside Hermes use JSON or flat YAML with simple block scalars. Changing a file after birth leaves the current life intact. A later persona command stages a copy for the next reset.

| Command | Effect |
|---|---|
| `/temir status`, `self`, `opinions`, `goals` | Inspect the profile, self-model, narrative, opinions or work and personal goals. |
| `/temir proactive on` or `/temir proactive off` | Permit or stop self-initiated turns. The default is off. |
| `/temir persona <path>` | Initialize from a local file or stage the next birth. |
| `/temir reset` | Immediately start a new life with proactivity off. Earlier entries remain in the log, outside active projections. |
| `hermes temir status` or `hermes temir doctor` | Inspect settings or check sequence and index integrity. |
| `hermes temir inspect --kind rd/decision --limit 5` | Inspect recent decisions. Filters include `--id` and `--session`. |
| `hermes temir replay` | Run a local, model-free prediction replay. |

## One turn

1. `pre_llm_call` records the trigger. Request middleware places recalled records, the original words, current context and preparation notice in that order. During tool chains it refreshes context in place, moving it to the front of the model's attention when self, body or permissions change. The frozen system section contains situational facts only.
2. Look first when useful. `recall` retrieves lexical and causal neighbors. `browse` expands IDs and follows causes. File reads, `emacs_observe` and desktop capture remain available before action.
3. `deliberate` requires situation, drive, activated IDs, people, two to four candidates and judgments on every shown experience. Candidate confidence is a per-decision distribution. Each subtraction needs a cited keep/lift review. Without comparable history, X refers to the current trigger. The plugin asks again after an all-excluded answer. A completed preparation directs execution and verification.
4. The resident can use Hermes `delegate_task` or start, steer, inspect and stop asynchronous work with `temir_worker`. Only the parent holds live worker handles. `create_goal`, `get_goal` and `update_goal` manage work. Worker reports return to the resident as evidence. The idle watchdog records stalls and semantic drift, pauses suspect goals and flags two consecutive rounds without progress.
5. Silence produces a provisional comparison only after a completed reply and at least ten quiet minutes, when the idle callback next runs. Speech or linked work completion supplies formal evidence. Unknown rewards are excluded from experience. Failed model judgments are recorded. Model-authored judgments are subjective.
6. `self_revise`, `narrate`, `opinion`, `appraise`, `goal`, `release` and `integrate` support revision and reflection. Changes require real evidence, stability and adaptability. `procedure_propose` compares a candidate with two controls on up to three real inputs. Adoption needs a cited difference judged beyond control variation. One revision may be probed again. See [the bundled skill](skills/temir-individual/SKILL.md).

When a human redirects an active turn, Temir links the correction to the previous request, refreshes recall and starts a new preparation. Earlier tool receipts keep their original links. After a decision, `deliberate({})` returns it again. Submit a revised plan with `candidates` to deliberate again. Duplicate submissions of the same effective plan share one decision.

## Operation and boundaries

- Use **one trusted individual per Hermes profile**. Memory is shared across its sessions and channels. Keep unrelated users in separate profiles. The default store is `plugin_data_dir("temir")/life/`. `TEMIR_HOME` explicitly overrides the profile root for isolated lives. Never share that override across tenants. The authoritative `log.jsonl` is append-only. Its byte-offset, word and cause index is rebuildable. Back up the log and protect the directory. Reset preserves history. The plugin never opens Hermes's conversation database.
- Redaction runs before persistence and extracted facts receive additional filtering. Treat the log as private. Pattern matching cannot identify every secret. No credentials are needed for the offline tests. In operation the host's active model handles fact extraction, comparisons, triage, reflection, drift checks and proposal probes. These calls can incur charges even with proactivity off. The plugin does not change thinking settings. Only visible model content is parsed.
- Set `plugins.entries.temir.settings.channels` to a list of allowed platform names or chat IDs. The default empty list accepts all. Pre-dispatch drops noise. Semantic group triage, speculative analysis, read-only prefetch and thread delivery run after Hermes admission. Worker inboxes arrive at the next model step. The source order is human, task or goal, thought, then host. New human input preempts autonomous work. External effects still follow Hermes approvals.
- Under `plugins.entries.temir.settings`, `reflection_interval_minutes` defaults to 60 (minimum 5) and `reflection_min_idle_minutes` defaults to 15 (minimum 1). Hermes at `f5d5b38c` raises intervals below 60 minutes to one hour. The watchdog keeps its hourly schedule and runs outside the worker loop. It needs a running host. Live worker capabilities expire with the process. Persistent goals and event links survive.
- Background outreach requires proactivity on, an available route and a human reply between initiatives. Gateway injection also requires `plugins.entries.temir.allow_gateway_injection`. Temir saves the Hermes route label when a human sends a keyed message. After a restart or a one-shot CLI turn, a thought without a session can use a saved chat route. Resetting or deleting a session retires its route.
- The reply guard checks stale copies, refused operations and short unexecuted promises. Hermes at `f5d5b38c` calls `pre_verify` only after file edits. For a non-editing request, a one-use `ctx.inject_message` continuation can resume the same preparation when the host accepts it. It is a queued follow-up, so the client may show an interim notice. The tool list is preserved. A declined injection is reported. Text checks are heuristics.
- SkillCompiler is optional. Temir consumes `skillcompiler:skill_proposed`, `skill_adopted`, `skill_executed` and `skill_revised` under that namespace. Adopted skills appear in preparation and runtime context. The outgoing events are `temir:deliberation_completed` and `temir:outcome_evaluated`. Receipts without an unambiguous association remain in the ledger.

## Research and implementation sources

The original PC theory, **PC = ST + E − RD = A**, defines personality control, state thinking space, stimulus or energy, feedback and action preparation, and actual action. Subtraction can change with experience. This implementation makes no empirical claim of personality growth.

| Source | Implementation |
|---|---|
| Temir (特密爾) `research/pc-theory/theory.md` §§公式、已確認的核心性質 and `research/decisions/ADR-0008-own-procedures.md` §§1–4, snapshot `0823617` | Mutable self, mandatory judgments and procedure comparison. |
| Temir `individual/src/rd/jitrl.ts` lines 30–45, 116–173 and 211–277, `0823617`. [JitRL](https://arxiv.org/abs/2601.18510) §§3.2–3.3 as implemented there | Discounted returns, neighbors, verbalized logits and normalized advantages. The lexical thresholds and replay gate are Temir extensions. |
| Elisp `my-agent-life-replay.el` lines 21–218, `my-agent-life-deliberate.el` lines 274–481 and `my-agent-life-outcome.el` lines 48–218 | As-of evidence, MSE grid, older two-thirds training and newer-third validation. At least 20 predictable cases and gain above twice the paired bootstrap standard deviation. Python uses a seeded standard-library RNG. |
| Elisp `my-agent-life-step.el` lines 54–145, `my-agent-life-focus.el` lines 74–116 and 247–349, `my-agent-life-promise.el` lines 15–90, `my-agent-turn-answer-repair.el` lines 114–168 | Request placement and evidence handling adapted to public Hermes callbacks. |
| Elisp `my-agent-life-energy.el` lines 42–116, `my-agent-life-rhythm.el` lines 29–89 and `my-agent-body-sense.el` lines 36–113 | Hanging matters, waking credit, sleep pressure, macOS power, VM pressure and sleep/wake observations. Linux uses available power supplies. |
| DeepSeek, [Super-agent.md, original article](https://zhuanlan.zhihu.com/p/2099987320443237060), §§2–6 | Router and workers, two-stage admission, thread subscriptions, inline references, asynchronous work, channel density, state separation and watchdog. |

## Test

```sh
python3 -m unittest discover -s tests -v
```

The suite uses temporary lives inside the checkout and labeled test doubles. It exercises mechanics without network access. Live model quality, permissions on a specific desktop and real channel delivery require separate checks.

---

## 繁體中文

Temir 是 Hermes Agent 1.0.4+ 的獨立開源外掛，採 MIT 授權。支援 Python 3.11 到 3.14，執行只需要標準函式庫與 SQLite。每個 Hermes 設定檔承載一個個體，同一個體在不同工作階段與通道間共享生命紀錄。請為不同使用者分開設定檔。

### 安裝與初始化

將本目錄複製到使用中設定檔的 `plugins/temir/`，確認根目錄有 `plugin.yaml` 與 `__init__.py`。在原始碼目錄執行 `hermes plugins validate .`、`hermes plugins doctor .`，再用 `hermes plugins enable temir` 啟用。重新啟動用戶端，若有工具限制，請在 `hermes tools` 開啟 `temir`。外掛隔離模式會略過 CLI 子命令註冊。

預設空白出生。第一次對話前可執行 `/temir persona <路徑>`，或設定 `TEMIR_PERSONA_FILE`。YAML、JSON 的 `model` 與 `narrative` 會寫成自我模型與人生敘事第一版。出生後可自行修訂。此時再指定檔案會保留給下次出生。`/temir reset` 會立即開始新生命、關閉主動發起功能，舊紀錄仍保留。

- 用 `/temir status`、`/temir self`、`/temir opinions`、`/temir goals` 查看狀態、自我、看法與目標。
- 用 `/temir proactive on` 或 `off` 管理主動發起。預設關閉。閒置時仍可私下反省與比對。這些輔助呼叫會使用目前模型，可能產生費用。開啟後，兩次主動開口之間必須先收到人的回話。人的要求優先。
- 在 `plugins.entries.temir.settings` 設定反省間隔 `reflection_interval_minutes`（預設 60 分鐘，最短 5 分鐘）與所需閒置時間 `reflection_min_idle_minutes`（預設 15 分鐘，最短 1 分鐘）。Hermes 版本 `f5d5b38c` 會將不足一小時的排程間隔調為一小時。
- 收到帶有路由標籤的真人訊息時，Temir 會記下該標籤。閘道重啟或執行單次 CLI 對話後，未指定對話的念頭仍可使用已儲存的路由。重設或刪除對話會停用對應路由。
- 用 `hermes temir status`、`inspect`、`doctor` 檢查紀錄與索引。`hermes temir replay` 只做本機計算，依較早的歷史選參數，再用較新的歷史驗證。
- 生命紀錄寫入外掛資料目錄的 `life/log.jsonl`。可用 `TEMIR_HOME` 指定隔離位置。請保護並備份日誌。機密過濾無法保證辨認所有敏感內容。

### 理論與操作

依據特密爾原創 PC 理論 `research/pc-theory/theory.md`，**PC = ST + E − RD = A**。扣除會隨經驗改變。個體可以先看檔案、桌面或用 `recall`、`browse` 回憶。動手前須完成 `deliberate`，逐筆判斷經驗，對扣除項目引用 X 編號並說明維持或解除的理由。全部扣除時會重問。決定動手後需實際執行並查證。沉默只算暫時觀察，不能推定滿意或完成。

使用者在同一回合中更正要求時，Temir 會把更正連到前一則要求，重新回憶並開始新的行動準備。先前的工具回執保留原有的因果連結。決策完成後，呼叫 `deliberate({})` 可查詢目前的決策。提交含有 `candidates` 的修訂計畫即可重新審議。重複提交相同的審議結果會沿用原決策。

特密爾 `ADR-0008-own-procedures.md` 第 1 到 4 節規範思考、扣除、比對、整合與念頭的修訂。變更要有穩定性及適應性的證據。採用新做法前，須用真實歷史輸入重跑現行做法兩次、候選做法一次，並指出超出原有變動的差異。這是實作機制，尚無本外掛的人格成長實驗結論。

架構參考 DeepSeek [Super-agent.md 原文](https://zhuanlan.zhihu.com/p/2099987320443237060) 第 2 到 6 節及上表列出的 Elisp 實作。常駐個體整合工作者回報，透過執行緒訂閱、摘要與因果連結按需追查。閒置監督會檢查停滯、偏離目標及連續無進展的回合。SkillCompiler 為選用外掛。

Hermes 此版本只在編輯檔案後觸發 `pre_verify`。若尚未執行就只說「好，我現在打開 Safari」，外掛會嘗試透過公開佇列接續一次原要求。閘道須允許注入訊息。若主機拒絕，會明確回報沒有執行。測試指令見上方，離線測試不代表真實模型、macOS 硬體或訊息通道的端到端結果。
