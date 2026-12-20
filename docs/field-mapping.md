# 來源映射

以下是第一輪 fixture 與 Field Mapping 的基線。來源欄位以 Notion 設計所載為依據，實際名稱、格式版本、型別與可用性以擷取樣本為準。表中的 complete 要有完整擷取及可判斷完整性的證據。

## Run 邊界

| 來源 | Run 錨點 | 邊界不足時 |
| --- | --- | --- |
| Deep Agents Canonical JSONL | Hook 明確標識的 root invocation | 有可靠 session ID 時保留 session scope，其餘標 unknown |
| Langfuse | 可辨識的 root Agent invocation，或由 producer 明確表示單一 Run 的來源 Trace | 保留來源 Trace 粒度。已知 Session 對應 session scope，其餘標 unknown |
| OpenCode Exec | 呼叫端明確標示的單次 Exec，或來源明確提供的執行邊界 | 能辨識 Session 就保留 session scope。缺失 step_finish 單獨反映 step 覆蓋度 |
| Codex Exec | `turn.started` 及可觀測的 `turn.completed` / `turn.failed`，Thread 為 session ID | 可判定 Turn 範圍時保留 Run 並標示終止資料缺失。無法可靠歸屬時依 Thread 證據保留 session，否則 unknown |

## 初版映射矩陣

| 來源欄位或證據 | Canonical 位置／型別 | Origin | Coverage／解析規則 |
| --- | --- | --- | --- |
| Langfuse `traceId`、`id`、`parentObservationId` | provenance IDs（字串），比較來源 ID 後建立 span parent（可空字串） | observed IDs / derived parent | 跨頁收集完畢才驗證 parent。缺失保持未連結並保留原 ID |
| Langfuse GENERATION + 已知格式的 I/O | MODEL，typed message list、可得 model/parameters/usage | observed 值 / derived 結構 | I/O 缺失標 unavailable。未知序列化格式保留未解析片段。只對確認完整的 context 標 complete |
| Langfuse TOOL / RETRIEVER | TOOL / RETRIEVAL typed payload | derived type / observed 值 | 缺 call ID 或結果時保留 Span，標示欄位缺失 |
| Langfuse AGENT / CHAIN / SPAN / 自定義 observation | AGENT 等已證實類型，或 OTHER | derived type / observed 證據 | 依 invocation/native evidence 或版本化 declaration。無可信語意時以 unparsed 保留未知內容 |
| OpenCode `step_start` / `step_finish` | STEP，狀態及 usage | derived span / observed 值 | 缺少其中一端時標 partial，無可用時間保持空值。usage 隸屬 STEP |
| OpenCode `tool_use` | TOOL，實際參數、結果與狀態，若有則保留 call ID | derived type / observed 值 | 欄位缺失保留 partial/unavailable。可靠 ID 才能連到 Model Call |
| OpenCode `text` / `error` | output message / ERROR event | observed 內容 / derived 結構 | 依來源證據定位訊息階段。缺失 prompt 或終止事件以 Coverage 表達 |
| Codex `thread.started`、`turn.*` | context.session_id、Run / root AGENT、執行狀態、Turn usage | observed IDs/usage / derived Run | Turn usage 留在 Run 或 AGENT。無時間時以來源序列保留順序 |
| Codex `item.started/updated/completed` 與 `item.id` | 同一 Turn 下的單一 item 生命週期 | derived 合併 / observed ID | 依來源序列處理更新。只有可觀測的終止或完成狀態才填入 |
| Codex command_execution / mcp_tool_call / web_search | TOOL，保留實際可得的 command、output、exit code、server、tool、args、result 或 error | derived type / observed 值 | 保留來源提供的截斷或缺失。命令結果與模型對結果的可見性分開 |
| Codex file_change / todo_list / agent_message / reasoning | file change 語意事件、PLAN_UPDATE、output message、來源提供的 reasoning summary | derived type / observed 內容 | file change 的 canonical subtype 待 PoC。訊息 phase 以來源證據標注。reasoning 按實際可見摘要保存 |
| Codex collab_tool_call | TOOL，加上有明確來源證據的跨 Agent link | derived type/link | 只有可靠關聯欄位才建 Link。子 Agent 的 Span 由其獨立可觀測資料支撐 |
| Deep Agents Hook Canonical Events | 按 event kind、invocation/parent/call IDs 組裝 AGENT、MODEL、TOOL、MIDDLEWARE 等 | observed 事件 / derived 結構 | 驗證 schema 版本。用樣本驗證 hook 順序、async、重試、並行及子 Agent |
| 未知事件／Message Part | OTHER 或 unknown part，留來源種類、位置及未解析片段 | observed 片段 / derived fallback | parse 狀態標 unparsed。已觀測內容的 Coverage 仍依實際取得範圍標記 |

PoC 要補每個部署版本的實際 source path、Canonical path、型別、必填與 nullable、Origin、Coverage、解析狀態、轉換與 golden fixture。比較跨來源時逐項核對相同的行為證據，來源特有的粒度及限制保留在輸出。資料遮蔽以 redacted 標示，觀測值與缺失值須能區分。

來源 [Notion §3、§4.10](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)。
