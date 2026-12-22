# 统一 AI 业务平台

A03、A09、A06 和 ADS_OPERATIONS 覆盖六个业务场景，A08 负责独立审校。首次运行请按[仓库快速启动](../README.md#快速启动)初始化 MySQL、导入演示数据、构建前端并启动 API。默认使用模型回放和样例数据，外部写入关闭。

[系统架构与代码导航](../docs/architecture.md) · [核心工作流与接口](../docs/contracts-and-workflows.md) · [开发与测试](../docs/development.md) · [配置示例](.env.example)

## 选择检索方式

以下操作均在 `commerce-ai-hub` 目录执行。仅运行默认演示时可以跳过。配置写入私有 `.env`，修改后需重启 API 和使用相同配置的后台进程。

| 员工助手运行方式 | `KNOWLEDGE_RETRIEVAL_MODE` | `KNOWLEDGE_COMPANY_ENGINE` | Redis 检索缓存 |
| --- | --- | --- | --- |
| 默认词法检索 | `LEXICAL` | 不参与 | 跳过 |
| 原有混合排序 | `HYBRID` | `legacy` | 可选 |
| 对比新旧排序，返回原有结果 | `HYBRID` | `shadow` | 跳过 |
| LlamaIndex 混合排序 | `HYBRID` | `llama` | 可选 |

A09 在已选政策内检索，由 `KNOWLEDGE_LLAMA_POLICY` 控制。A03 在新分析快照中记录正式补货条款，由 `KNOWLEDGE_LLAMA_REPLENISHMENT` 控制。两项默认均为 `false`，可独立启用，不使用员工助手的 Redis 缓存。

## 构建公司知识索引

1. 确认应用数据库已初始化，本机 Ollama 已提供 `bge-m3:latest`，Milvus 可用。默认端口分别为 `11434` 和 `19530`。要用 LlamaIndex 的 `IngestionPipeline` 构建新索引，先在 `.env` 设置 `KNOWLEDGE_LLAMA_INGESTION=true`。
2. 在测试环境核对[发布包](docs/company-knowledge/README.md)的版本、有效期和授权范围。将下方 `PUBLISHER_ID` 换成具有 `DOCUMENT_PUBLISHER` 角色的用户 ID。示例仅导入一份业务规范，已导入该版本时跳过第一行。

   ```powershell
   uv run hub documents import "docs/company-knowledge/跨境电商业务政策与操作规范.json" --actor PUBLISHER_ID
   uv run hub documents index --actor PUBLISHER_ID
   uv run hub documents status --actor PUBLISHER_ID
   ```

3. 确认 `state` 为 `ACTIVE` 且 `chunkCount` 大于零。若返回 `INDEX_REQUIRED`，请先检查发布结果和索引构建日志。相同资料、模型和配置可能复用已有索引。
4. 在 `.env` 设置 `KNOWLEDGE_RETRIEVAL_MODE=HYBRID`。可先用 `KNOWLEDGE_COMPANY_ENGINE=shadow` 对比排序，检查实际进入比对的请求是否返回 `facts.retrieval.shadowMatch=true`，再切换为 `KNOWLEDGE_COMPANY_ENGINE=llama`。

[离线构建流程图](docs/llamaindex-rag.md#2-离线构建) · [在线检索流程图](docs/llamaindex-rag.md#3-在线检索) · [检索适配器](src/commerce_hub/modules/intelligence/retrieval/llama/)

## 启用 Redis 检索缓存

本机 sandbox 使用独立实例 `127.0.0.1:16379`。先确认已有活动索引，选择 `legacy` 或 `llama`，并启动 Docker Desktop。以下命令会修改私有 `.env`，启用 `HYBRID`、Redis、检索缓存和软锁，保留选定的排序引擎。

```powershell
uv run python deploy/rag-redis/setup_cache.py init
docker compose -f var/private/redis/compose.yaml up -d
uv run python deploy/rag-redis/setup_cache.py check
```

[初始化脚本](deploy/rag-redis/setup_cache.py)会为首次部署生成密码和签名密钥，重复运行时复用匹配的配置。请将 `.env` 和 `var/private/redis/` 保留在本机。检查通过后重启 API 和后台进程。

| 要验证什么 | 查看哪里 |
| --- | --- |
| 配置是否生效 | 在 [运行能力](http://127.0.0.1:8015/health/capabilities) 中检查 `companyKnowledge.retrievalCache.active`。这个字段只反映开关状态 |
| Redis 能否读写 | 上面的 `check` 命令验证认证、访问范围、临时键读写和软锁释放 |
| 本次查询是否命中 | 使用相同账号、店铺范围和问题，向 `POST /assistant/ask` 发起两次请求，使用不同的幂等键。若首次返回 `facts.retrieval.cacheStored=true`，在有效期内再次请求时查看 `facts.retrieval.cacheState` 是否为 `HIT` |

Redis 不可用时，系统直接检索原始数据。要停用缓存，将 `RETRIEVAL_CACHE_ENABLED=false` 写入 `.env` 并重启服务，无需重建索引。要恢复默认词法检索，设置 `KNOWLEDGE_RETRIEVAL_MODE=LEXICAL` 并重启。

有关有效期、失效条件和隔离测试，见 [Redis 缓存设计](docs/llamaindex-rag.md#4-redis-检索缓存)和[测试与复现](docs/llamaindex-rag.md#5-测试与复现)。
