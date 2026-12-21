# LlamaIndex 知识检索接入与验证

员工问答、客服政策和补货解释有不同的证据边界。员工检索按当前可见章节排序，A09 仅在已选政策中查找片段，A03 仅允许引用全员可见的正式补货条款。三个入口均不能直接触发退款、采购或库存调整。

## 1. 启用与回退

在 `commerce-ai-hub` 下使用 Python 3.12 和 `uv sync --locked` 安装锁定依赖。LlamaIndex 只引入 `llama-index-core`。公司库继续使用项目的本地 Ollama 和 Milvus 客户端，不需要为检索配置云端生成模型。

| 设置 | 默认值 | 可用行为 |
|---|---|---|
| `KNOWLEDGE_RETRIEVAL_MODE` | `LEXICAL` | 保留员工词法入口。改为 `HYBRID` 后才启用公司混合路径 |
| `KNOWLEDGE_COMPANY_ENGINE` | `legacy` | `legacy` 原排序，`shadow` 在同一授权候选和向量响应上比较两个排序器并返回原结果，`llama` 使用新排序器 |
| `KNOWLEDGE_LLAMA_INGESTION` | `false` | `true` 在构建新一代公司索引时走 IngestionPipeline |
| `KNOWLEDGE_LLAMA_POLICY` | `false` | `true` 在 A09 已选政策中按词项重合度检索并检查每份政策的证据覆盖 |
| `KNOWLEDGE_LLAMA_REPLENISHMENT` | `false` | `true` 在创建新的 A03 分析快照时冻结 B04-2 的来源引用 |

配置通过环境变量或私有 `.env` 提供。API 和后台工作进程需使用一致配置并重启。`GET /health/capabilities` 的 `companyKnowledge.llamaIndex` 显示配置状态，`inactive` 表示员工入口仍在使用 `LEXICAL`。索引是否可用还要查 `documents status`。

推荐先在测试环境启用离线构建、检查活动代，再以 `shadow` 观察员工检索。`facts.retrieval.shadowMatch` 比较命中顺序、分数和关键词命中数，只有实际进入比对的查询才有该字段。比对失败先核对 `shadowError`、模式及代次。全部满足预期后再切换 `llama`。A09 和 A03 可分别灰度。

回退时将对应开关恢复默认值。已创建分析的证据继续按原快照校验，不能用关闭开关绕过撤权。关闭 Pipeline 不会删除索引或撤回文档。索引输入和表结构兼容，若来源、模型或权限发生变化，应按当前资料重建。无可用的向量服务时，可把员工入口切回 `LEXICAL`。

## 2. 离线构建

```mermaid
flowchart TB
    A[审核后的 Markdown 与发布描述] --> B{发布角色、版本与章节授权有效？}
    B -->|否| C[退回修订]
    B -->|是| D[DocumentPublisher 保存原文与章节]
    D --> E[按条款切分并登记稳定块 ID]
    E --> F{语料、模型、集合与当前代一致？}
    F -->|是| G[复用当前代]
    F -->|否| H[构建租约与新代成员清单]
    H --> I{启用 LlamaIndex？}
    I -->|是| J[TextNode 与异步 IngestionPipeline]
    I -->|否| K[原有批量接口]
    J --> L[Ollama 本地 BGE-M3]
    K --> L
    L --> M[Milvus 分代写入与成员回读]
    M --> N{来源、租约与模型复核通过？}
    N -->|是| O[MySQL 事务切换活动指针]
    N -->|否| P[阻止切换并保留原指针]
    L -.->|失败| P
    M -.->|失败| P
```

保留原有 900 字符、120 字符重叠和章节权限边界。每批最多 16 个节点，转换器只读取既有 `index_text`，不拼接权限、原始路径等元数据。框架缓存关闭。Milvus 存放 1024 维向量，写入器和完整性校验仍由 `KnowledgeIndexer` 管理。启用新管线不会强制重建相同指纹的活动代。

在已经初始化的**测试环境**，确认 Ollama 已提供 `bge-m3:latest`、Milvus 可用。把 `PUBLISHER_ID` 替换为拥有 `DOCUMENT_PUBLISHER` 角色的实际用户 ID。先核实发布描述内的资料和有效期，按需要导入已审核的包。

```sh
uv run hub documents import "docs/company-knowledge/跨境电商业务政策与操作规范.json" --actor PUBLISHER_ID
uv run hub documents index --actor PUBLISHER_ID
uv run hub documents status --actor PUBLISHER_ID
```

原代失败时可用 `uv run hub documents index --actor PUBLISHER_ID --retry-generation GENERATION_ID` 重试。仅当失败代的来源与配置仍然一致时允许重试。测试脚本使用临时有效期，实际发布不可照搬这种处理。

## 3. 在线检索

```mermaid
flowchart TB
    A[校验会话与业务范围] --> B{问题类型}
    B -->|仅查事实| C[授权只读工具]
    B -->|员工制度| D[过滤有效版本、文档与章节角色]
    D --> E{检索模式}
    E -->|LEXICAL| F[章节词法排序]
    E -->|HYBRID| G[授权块集与活动代检查]
    G --> H[本地向量查询与来源核验]
    H -->|通过| I[阈值筛选与 BM25 排名融合]
    H -->|允许降级| J[BM25 词项重合过滤]
    H -->|来源不符| K[阻断]
    F --> L[复查权限与哈希]
    I --> L
    J --> L
    L -->|无证据| M[明确缺口]
    L -->|有证据| N[受约束生成与逐段引用校验]
    B -->|A09| O[读订单事实并按政策族选版]
    O --> P[在已选片段中检索]
    P -->|缺政策覆盖| M
    P -->|覆盖充分| Q[登记证据并执行规则判断]
    B -->|A03| R[冻结正式 SOP 引用与业务快照]
    R --> S[计算建议量并检查质量]
    S -->|就绪| T[独立登记事实与可用的 SOP]
    Q --> U[分析草稿和独立审校]
    T --> U
```

- **员工问答**。正常混合检索只让通过向量阈值的块进入 RRF，结果最多 5 条。正常空召回和服务故障分别处理。权限、哈希或代次异常直接阻断。`shadow` 不增加第二次 Embedding、Milvus 查询或答案生成。原问题中要求私密或其他来源事实的查询沿用前置拦截。
- **A09**。保留政策族、市场、国家、品类、日期、替代关系和版本冲突检查。新检索器按原始词项规则排序，每份已选政策至少保留一个命中。证据不足时报告 `EVIDENCE_GAP`。订单评估预留一条订单事实位置，政策片段最多 7 条。回传项目原始片段及定位，规则引擎继续决定处置结果。
- **A03**。仅从 `COMPANY-BUSINESS-POLICIES` 的正式业务版本精确查找 B04-2，排除建议稿、并行冲突版本、受限章节和合成资料。不存在唯一条款时注明限制。制度引用只进入分析证据，不进入数值指标的事实依据。撤权或来源变化时阻断旧证据回读。

## 4. 测试与复现

先配置隔离测试库。`tests/conftest.py` 只允许本机 13309 端口的 `commerce_hub_agents` 数据库，测试会清理其中的表。不要把测试连接指向应用数据。以下 PowerShell 命令在 `commerce-ai-hub` 目录运行。

```powershell
uv run pytest -q tests/unit/test_llama_rag.py tests/integration/test_llama_rag.py
$env:KNOWLEDGE_COMPANY_ENGINE = "llama"
$env:KNOWLEDGE_LLAMA_INGESTION = "true"
$env:KNOWLEDGE_LLAMA_POLICY = "true"
$env:KNOWLEDGE_LLAMA_REPLENISHMENT = "true"
uv run pytest -q tests/integration/test_knowledge_hybrid.py tests/integration/test_knowledge_indexer.py tests/integration/test_cx_handler.py tests/integration/test_unified_graph.py
```

本机已运行 Ollama 和 Milvus 时，可单独开启真实检索测试。

```powershell
$env:KNOWLEDGE_LIVE_TESTS = "1"
uv run pytest -q -s tests/integration/test_llama_rag_live.py
```

真实测试使用测试库中的四份样例、临时有效期和一次性 Milvus 集合，结束后只清理本次创建的集合。`recallAt5` 按文档及章节统计，`noAnswerAccuracy` 统计负例空命中比例。`compared` 为实际进入排序比对的问题数。`p95Ms` 覆盖检索及影子比对，不含回答生成。离线回归无法衡量真实客户答复质量。

**本地回归记录（2026-12-21）**　对四份资料的 82 个片段使用 BGE-M3、Milvus 和影子比对，运行 `company_knowledge_holdout_v2.json`。30 道正例全部在前五条命中目标文档与章节，10 道负例均为空结果。36 道进入排序的查询新旧结果一致，另外 4 道在前置检查被拦截。该轮检索 P95 为 844 毫秒，仅反映这次本机样例和缓存条件，不作为生产延迟承诺。测试未调用付费生成模型。

## 5. 实现位置与后续实验

- [LlamaIndex 适配器](../src/commerce_hub/modules/intelligence/retrieval/llama/)　[混合读取器](../src/commerce_hub/modules/intelligence/retrieval/company/hybrid.py)　[索引构建器](../src/commerce_hub/modules/intelligence/retrieval/company/indexer.py)
- [A09 政策筛选](../src/commerce_hub/modules/domain/scenarios/cx_knowledge/policy.py)　[A03 分析候选](../src/commerce_hub/modules/domain/scenarios/replenishment/handler.py)　[证据复验](../src/commerce_hub/modules/analysis/evidence/sink.py)
- [本地对照测试](../tests/integration/test_llama_rag_live.py)　[权限与业务测试](../tests/integration/test_llama_rag.py)

本次保留已审核的 Markdown 发布方式与 A09 的词项检索。PDF、Word、表格 Reader、独立政策向量库、双路并集、模型改写、重排及 Redis 检索缓存均属于独立实验，需要另行评测再启用。
