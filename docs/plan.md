# 實作計畫與驗收

[實作意圖](intent.md)定義需求 N1–N5。[技術規格](spec.md)與[來源映射](field-mapping.md)說明契約。核取方塊涵蓋實作與對應 PoC 驗收。

## 交付順序

1. [x] **樣本與 Schema（N1、N2）**。五組合成任務實際擷取通過 Schema v0.1、來源映射、可重現 JSON、型別和參照驗證。
2. [x] **JSONL 垂直切片（N1、N2、N4）**。完成 Canonical JSONL、Deep Agents Hook、Local File Store、OpenCode 和 Codex Exec。測試覆蓋多 Run、scope 降級、未知片段、壞行、並行工具關聯、retry 事件、來源序列及重複 item 更新。
3. [x] **Langfuse 選取與映射（N1、N2、N3）**。Langfuse v4.101.0 實際驗證基本與進階條件、子 observation 選取、分頁、field groups 和完整父子關係。測試覆蓋排序、去重、限流、中斷及 v1 頁碼相容模式。Score／Feedback 條件可由呼叫端選取 reference，正式部署的能力依其 API 版本與設定驗證。
4. [x] **共用儲存與取得（N4）**。PostgreSQL JSONB 快照與 Python remote client 已實作，PostgreSQL 17 測試涵蓋 get、search、export、project 資料隔離、並行寫入、重試與舊快照回讀。正式部署寫入前需套用該專案的遮蔽與 retention 政策。
5. [x] **下游契約與本機效能驗收（N5）**。以實際 Trace 查核 output、tool trajectory、錯誤、Context Coverage 與固定版本證據回讀。Auto-Tuning bridge 交由現有歷史 loader 驗證。Harness²／WikiSkill 的比較與回查依據由共用契約及快照測試驗證，實際評估和 Lesson 生成在下游執行。目前工作區的 Agent Evaluation 為設計文件。正式環境的延遲、資料體積與 retention 另納入部署驗收。

## 樣本矩陣

| 實際樣本 | 優先核對 |
| --- | --- |
| Deep Agents 0.7.53 × Hook JSONL | 實際 runtime 與本機合成模型，覆蓋 sync／async Model、Tool、root 及例外，另有 sub-agent scope 測試 |
| Deep Agents 0.7.53 × Langfuse 4.101.0 | Python SDK 5.3.0 callback，實際回讀 10 個 observations，核對 workflow、文字輸出、工具關聯與 Model Context Coverage |
| OpenCode 1.19.6 × Exec JSONL | 原生 CLI 輸出 STEP、TOOL、text。步驟終止缺失由合成 regression fixture 測試 |
| OpenCode 1.19.6 × Langfuse 4.101.0 | 官方 plugin 0.7.0，實際回讀 5 個 observations，核對 TURN、Model、工具、call ID 與來源專屬 metadata |
| Codex 0.175.0 × Exec JSONL | 原生 CLI 輸出 Thread、Turn、工具生命週期、Turn usage。最終輸出由同次 `--output-last-message` 擷取 |

五組使用同一合成讀取任務並產出 `42`。釘選版本的 [原生 fixture](../tests/fixtures) 移除了暫存路徑和識別資訊，保留驗證所需的欄位。額外 regression fixture 涵蓋失敗、retry、並行、sub-agent、不完整擷取、compaction、未知 message/event、多輪與無可靠邊界。

## 可驗收的輸出

- **確定性與結構**。掃過五組樣本並保存各來源 golden summary。相同輸入、設定、schema 和 normalizer 版本可得到相同穩定序列化。比對原始證據、限定可用時間與關係，並驗證原始 request、實際執行與後續 Model Context 各自保留。
- **讀寫一致性**。Local 與 Shared Store 回傳同一 Canonical payload。並行重試只建立一個等價快照。權限越界測試覆蓋 get、search/list、export。擷取、轉換與保存分別回報失敗或部分資料。
- **效能基線**。用相同版本及有記錄的環境量測擷取、轉換、驗證、寫入、讀取或匯出之耗時、峰值記憶體、單筆與批次大小、DB IO、實際查詢計畫。用不同 Trace 規模與重複寫入做基準，取得數據後決定索引與是否需要大型 payload 儲存。效能門檻待基線與目標工作負載確認。

## 本機效能基線

Apple Silicon、Python 3.12、Docker PostgreSQL 17。使用含 10／100／1000 個 command item 的合成 Codex JSONL，單筆快照逐筆讀寫，每項取五次中位數。PostgreSQL 時間包含 loopback 連線。

| Span 數 | JSON 大小 | 轉換峰值 Python 分配 | 讀 JSONL | 轉換 | Local 首次寫入／讀回 | PG 首次寫入／重試／讀回 | PG 搜尋／匯出 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 11 | 10.4 KiB | 58 KiB | 0.06 ms | 0.12 ms | 0.68／0.15 ms | 2.57／2.67／2.04 ms | 1.99／2.19 ms |
| 101 | 92.1 KiB | 462 KiB | 0.30 ms | 0.89 ms | 2.26／1.09 ms | 4.89／6.37／3.57 ms | 1.89／3.72 ms |
| 1001 | 910 KiB | 4.48 MiB | 2.73 ms | 9.74 ms | 21.94／10.61 ms | 38.73／48.78／19.84 ms | 1.94／19.78 ms |

測試資料的 project/source 條件加時間排序使用 `agent_trace_snapshots_project_created_idx`，共 2 個 shared hit blocks、0 個 shared read blocks。Langfuse 本機單次驗證以每頁最多 3 個 observations 擷取。10 個 observations 的選取／讀取為 58／88 ms，5 個 observations 為 9／37 ms。保留初始索引。正式環境指標依部署與工作負載量測。

## 正式部署驗收

| 決策 | 所需證據 |
| --- | --- |
| Langfuse 版本、選取能力與遮蔽資料 | 部署使用的 API 版本、已核准的小量樣本、環境與 project scope |
| 權限、retention 與資料體積 | 正式 project grants、資料治理政策和代表性的效能量測 |
| 評估服務介接與最小 Coverage | Agent Evaluation 可呼叫入口及各下游的資料需求 |

來源 [Notion §8 及 2026-12-20 決策紀錄](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)。
