# 實作計畫與驗收

[實作意圖](intent.md)定義需求 N1–N5。[技術規格](spec.md)與[來源映射](field-mapping.md)記錄待樣本驗證的契約。所有核取方塊皆為後續實作或 PoC 驗收。

## 交付順序

1. [ ] **樣本與 Schema（N1、N2）**。先取得下表五組資料，記錄 producer、實際版本、來源／擷取方式、遮蔽和已知缺欄。用樣本定稿 Pydantic v0.1 model、typed payload、未知片段、Event/Link 方向、Coverage 摘要與識別規則。通過合法／非法契約測試和固定 golden serialization。
2. [ ] **JSONL 垂直切片（N1、N2、N4）**。先完成 Canonical JSONL、最小 Deep Agents Hook 與 Local File Store，再完成 OpenCode 和 Codex Exec。用相同輸入重跑比較 Canonical payload；驗證 Run 多筆、scope 降級、未知片段、壞行定位、並行、重試、來源序列與重複 item 更新。
3. [ ] **Langfuse 選取與映射（N1、N2、N3）**。驗證目標部署的 filters、sort、limit、cursor、field groups、Score/Feedback 能力。用子 observation 命中和跨頁重複 trace ID 測試選取。以只讀擷取驗證完整觀測集合、父子重建、I/O 格式、限流與擷取中斷。
4. [ ] **共用儲存與取得（N4）**。實作 PostgreSQL JSONB 快照與 Python remote client，覆蓋 get、search/list、export、project 資料隔離、原子寫入與重試。將同一 Trace 重新正規化為新版本後，測試舊 Evidence Reference 仍可讀取。部署寫入前確認遮蔽與 retention。
5. [ ] **下游與效能驗收（N5）**。用 Agent Evaluation 查核 output/trajectory/diagnosis，Harness² 對照同任務的 baseline/candidate，WikiSkill 回查跨任務證據。用既有 Auto-Tuning loader 驗證 bridge 輸出的來源參照和完整性。資料不足案例要能回報缺失的 capability。

## 樣本矩陣

| 實際樣本 | 優先核對 |
| --- | --- |
| Deep Agents × Hook JSONL | Invocation、Model Context、工具執行、Middleware State Change、async 與 sub-agent |
| Deep Agents × Langfuse | Observation API 版本、父子重建、field groups、Model I/O 與使用量 |
| OpenCode × Exec JSONL | step/tool/error、缺失 prompt 或終止事件、多輪與來源版本 |
| OpenCode × Langfuse | 共用 Langfuse adapter、producer 特有欄位與已知格式 |
| Codex × Exec JSONL | Thread/Turn/Item、更新去重、Turn usage、可見 Context 與時間限制 |

固定同一個合成任務，至少觸發一次工具呼叫並產生可比對結果。另取失敗、retry、並行、sub-agent、截斷、compaction、自定義 middleware、未知 message/event、多輪與無可靠邊界情境。若某來源沒有該能力，樣本驗證 Coverage 與 scope 的降級。Repo fixtures 使用合成或已核准的去識別資料。

## 可驗收的輸出

- **確定性與結構**。掃過五組樣本並保存各來源 golden summary。相同輸入、設定、schema 和 normalizer 版本可得到相同穩定序列化。比對原始證據、限定可用時間與關係，並驗證原始 request、實際執行與後續 Model Context 各自保留。
- **讀寫一致性**。Local 與 Shared Store 回傳同一 Canonical payload。並行重試只建立一個等價快照。權限越界測試覆蓋 get、search/list、export。擷取、轉換與保存分別回報失敗或部分資料。
- **效能基線**。用相同版本及有記錄的環境量測擷取、轉換、驗證、寫入、讀取或匯出之耗時、峰值記憶體、單筆與批次大小、DB IO、實際查詢計畫。用不同 Trace 規模與重複寫入做基準，取得數據後決定索引與是否需要大型 payload 儲存。效能門檻待基線與目標工作負載確認。

## PoC 後定稿的決策

| 決策 | 所需證據 |
| --- | --- |
| v0.1 精確欄位、ID 穩定性和快照等價規則 | 五個來源 golden fixtures、重跑與不同版本資料 |
| Langfuse 最低支援版本、選取能力與 I/O decoder | 已部署版本、小量實際 API 回應、分頁和缺欄樣本 |
| 跨專案查詢、遮蔽、retention 與資料體積 | 權限測試、資料治理要求、效能量測 |
| 下游介接與最小 Coverage | Agent Evaluation 可呼叫入口、Auto-Tuning loader、Harness²/WikiSkill 範例 |

來源 [Notion §8 及 2026-12-20 決策紀錄](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)。
