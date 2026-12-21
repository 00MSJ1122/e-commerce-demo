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
    G --> R1{可复用的 Redis 排名？}
    R1 -->|是| L
    R1 -->|否| H[获取查询向量并执行向量检索与来源核验]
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

## 4. Redis 检索缓存

缓存仅用于员工助手的公司库 `HYBRID` 路径。`legacy` 和 `llama` 可独立使用这套缓存，`shadow` 绕过缓存，确保实际比较两套排序结果。`LEXICAL`、A09 政策清单、A03 快照、订单和库存事实保持原有路径。每次新请求都经过授权和原有的生成预算、费用账本及引文校验。Redis 中不保存问题原文、文档正文、模型回答或业务决定。

### 4.1 配置和隔离

在 `commerce-ai-hub` 目录下操作。先配置私有 `.env`，确认业务已有可用的 HYBRID 索引，且 Docker Compose 可用。对本机 sandbox 环境，使用[初始化脚本](../deploy/rag-redis/setup_cache.py)和 [Compose 模板](../deploy/rag-redis/compose.yaml)部署专用实例。

```bash
uv sync --locked
uv run python deploy/rag-redis/setup_cache.py init
docker compose -f var/private/redis/compose.yaml up -d
uv run python deploy/rag-redis/setup_cache.py check
```

- `init` 将检索模式设为 `HYBRID`，启用 Redis、检索缓存和软锁，保留现有的 `legacy` 或 `llama` 引擎。`shadow` 会绕过缓存，因此脚本会停止。需要切换到 LlamaIndex 时，先完成对应索引的构建和验证。
- 首次初始化将默认地址替换为带认证的 `127.0.0.1:16379` 地址，生成独立密码和签名密钥，已有有效签名密钥会保留。脚本将凭据写入本机 `.env`，将 Compose 文件和使用密码摘要的 [Redis 配置](../deploy/rag-redis/redis.conf.template)写入 `var/private/redis/`。重复执行会复用匹配的凭据。发现自定义端点或文件冲突时停止，保留原配置。请勿提交私有文件。
- 实例仅发布到本机回环地址，不占用宿主机的 6379 端口。账号 `rag` 仅可操作 `commerce:sandbox:*` 键。实例关闭持久化，使用 128 MiB 数据内存上限及 `allkeys-lru` 淘汰策略。
- `check` 使用私有配置校验认证、越界访问拒绝、临时键读写和按令牌解锁。检查通过后重启 API 和使用该配置的工作进程。`GET /health/capabilities` 中的 `companyKnowledge.retrievalCache` 仅表示开关状态，连通性以实际探测为准。

下列配置展示启用后的开关和默认 TTL。保留脚本生成的 `REDIS_URL` 和 `REDIS_CACHE_SIGNING_KEY`。

```dotenv
KNOWLEDGE_RETRIEVAL_MODE=HYBRID
REDIS_ENABLED=true
RETRIEVAL_CACHE_ENABLED=true
REDIS_SOFT_LOCK_ENABLED=true
CACHE_RETRIEVAL_TTL_SECONDS=300
CACHE_EMBEDDING_TTL_SECONDS=86400
```

- 默认两个缓存开关及软锁均关闭。关闭 `RETRIEVAL_CACHE_ENABLED` 并重启即可回到原检索逻辑，无需重建向量索引或清空 Redis。设置 `CACHE_EMBEDDING_TTL_SECONDS=0` 仅关闭查询向量缓存，已有记录按原 TTL 自然过期。
- 本机回环地址允许 `redis://`，远程仅接受 `rediss://`。连接 URL 不接受查询参数。使用专用实例，设置内存和淘汰策略，限制账号访问 `commerce:*` 下的业务键。缓存依赖 GETRANGE、SET，启用软锁还需允许 EVAL 和脚本内的 GET、DEL。凭据通过私有配置注入。
- 多进程共享时通过密钥管理器提供相同的 `REDIS_CACHE_SIGNING_KEY`，使用至少 32 个字符的高熵随机密钥。留空时进程随机生成签名密钥，重启或跨进程通常会冷启动。密钥轮换或提高 `REDIS_NAMESPACE_VERSION` 会切换键空间，无需批量删除旧键。
- 签名用于校验数据完整性，不能隐藏向量内容。查询向量属于敏感派生数据。不能保留向量的环境应关闭向量缓存。每个值最多 256 KiB，使用签名和严格类型的 JSON，不反序列化可执行对象。

### 4.2 命中与失效流程

```mermaid
flowchart TB
    A[当前授权与原文校验] --> B[核对活动索引、模型摘要与可见块集合]
    B --> C{排名缓存命中且校验通过？}
    C -->|是| D[重建有序块 ID 与分数]
    C -->|否| E{查询向量可复用？}
    E -->|是| F[使用已校验向量]
    E -->|否| G[调用本地 Embedding]
    F --> H[Milvus 检索与受限融合排序]
    G --> H
    H -->|成功| I[重新检查权限、块哈希与索引代次]
    D --> I
    I -->|不一致| J[中止并提示重新取证]
    I -->|一致| K[只在正常非空回源时写入缓存]
    K --> L[返回当前原文给回答服务]
    H -->|可降级错误| M[原有 BM25 降级与复核，不写缓存]
```

| 投影 | 键的约束 | 命中后省去的操作 | 缺省有效期 |
|---|---|---|---|
| 排名 | 环境、租户摘要、服务端身份与店铺范围、授权周期、文档类型、当前可见块摘要、索引代次、模型摘要、检索参数、算法版本和问题摘要 | 查询向量化、Milvus 搜索及融合排序 | 300 秒，随机增加 0–30 秒 |
| 查询向量 | 同一作用域、可见块集合、索引与模型版本、问题摘要。可跨排序阈值复用 | 仅查询向量化 | 86400 秒，随机增加 0–300 秒 |

问题摘要使用实际嵌入输入的 HMAC，保留大小写和空格差异。检索结果只包含有序块标识、版本、分数、命中数及有效期。命中后仍会访问当前授权、原始资料和模型指纹。文档撤销、角色调整、索引换代或模型变化不等待 TTL。只有通过复核的非空混合结果可以写回。空命中、无可见内容、降级、失败或要求私密事实的请求均不写入。

Redis 访问异常直接回源。默认连接超时 100 毫秒，命令上限 200 毫秒，最多 20 个连接。连续三次异常后跳过缓存 10 秒。软锁使用 `SET NX PX` 和带随机令牌校验的释放脚本，竞争方等待 80 毫秒后只重查一次，仍未命中则自行查询。它减少重复请求，不提供业务互斥保证。

### 4.3 诊断与复现

`POST /assistant/ask` 的公司库响应在 `facts.retrieval` 下返回 `cacheState` 和 `embeddingCacheState`。`HIT` 表示复用，`MISS` 表示未找到可信记录，`BYPASS` 表示未尝试或 Redis 不可用。`cacheStored` 和 `embeddingCacheStored` 在尝试写入时指明结果。`embeddingCalls` 表示本次实际调用次数。相同问题需用不同的幂等键验证，以排除整次请求重放。

先按照下节配置隔离测试库。真实 Redis 测试使用单独的 `KNOWLEDGE_REDIS_TEST_URL`，不能指向业务实例。以下命令在本机新建一次性测试容器，实验完成后停止该容器。最后一项测试还需要已配置的 Ollama 与 Milvus。

```powershell
docker run --rm -d --name commerce-rag-test -p 127.0.0.1:16379:6379 redis:7.0
$env:KNOWLEDGE_REDIS_TEST_URL = "redis://127.0.0.1:16379/0"
uv run pytest -q tests/unit/test_retrieval_cache.py tests/integration/test_retrieval_cache.py
$env:KNOWLEDGE_LIVE_TESTS = "1"
uv run pytest -q -s tests/integration/test_llama_rag_live.py
docker stop commerce-rag-test
```

一次本地对照中，V24 库存差异、V26 采购补货、V28 物流索赔的首次检索用时分别为 750、672、750 毫秒，再次命中用时分别为 406、422、359 毫秒。三次命中返回与原检索一致的证据，查询向量调用均为零。样本仅覆盖三道题，不含回答生成时间。

## 5. 测试与复现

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

## 6. 实现位置与后续实验

- [Redis 缓存](../src/commerce_hub/modules/intelligence/retrieval/company/cache.py)　[缓存隔离与失效测试](../tests/integration/test_retrieval_cache.py)

- [LlamaIndex 适配器](../src/commerce_hub/modules/intelligence/retrieval/llama/)　[混合读取器](../src/commerce_hub/modules/intelligence/retrieval/company/hybrid.py)　[索引构建器](../src/commerce_hub/modules/intelligence/retrieval/company/indexer.py)
- [A09 政策筛选](../src/commerce_hub/modules/domain/scenarios/cx_knowledge/policy.py)　[A03 分析候选](../src/commerce_hub/modules/domain/scenarios/replenishment/handler.py)　[证据复验](../src/commerce_hub/modules/analysis/evidence/sink.py)
- [本地对照测试](../tests/integration/test_llama_rag_live.py)　[权限与业务测试](../tests/integration/test_llama_rag.py)

本次保留已审核的 Markdown 发布方式与 A09 的词项检索。PDF、Word、表格 Reader、独立政策向量库、双路并集、模型改写及重排均属于独立实验，需要另行评测再启用。
