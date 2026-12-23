# AGENTS.md — com.fsqhn.image-searcher

MaiBot 插件：群里发图反查原始出处与社交账号。五家以图搜图并行，候选逐张比 dHash，只有同一张图才给账号。本文件只留地图、命令、判断标准和硬规则；机制细节、平台事实、133 条坑与排障顺序在 [docs/agent-notes.md](docs/agent-notes.md)，逐单记录在 [docs/cases.md](docs/cases.md)。

## 地图

| 位置 | 职责 |
|---|---|
| `plugin.py` | 生命周期、取图、编排、`@Tool` / `@Command` / 钩子 |
| `core/engines.py` | 五引擎适配、候选验证、`ENGINES_VERSION` |
| `core/hashing.py` | dHash 指纹、`prepare_upload` 压图 |
| `core/extract.py` · `core/handles.py` | 平台与账号归一、X 页面类型；从标题和水印抽名字、变体匹配 |
| `core/vision.py` | 拼图复核、水印两步读、降级判定 |
| `core/grok.py` · `core/identity.py` | Grok 检索与排序；微博 UID/昵称、按名字跨平台找号 |
| `core/formatting.py` · `core/render.py` | 转发节点、文案、miss 布局、trace；首发 /「图」的长图渲染 |
| `tests/` | 1359 项 unittest |

## 主干

```mermaid
flowchart TD
    A["Tool / Command"] --> B["_start_task"]
    B --> C["_run_task → _search"]
    C --> D{"按图缓存命中"}
    D -->|是| Z["build_result_forwards"]
    D -->|否| E["五引擎并行 → _sauce_route → _verify"]
    E --> F["_rank → 视觉复核 + Grok 并行"]
    F --> G["水印／署名／微博／付费页反查"]
    G --> Z
```

两条入口一套逻辑：`image_search` 与 `@Command` 都走这条主干，`force` 要两条一起传。搜索 30–60 秒，Tool 立即返回 `task_id`。

## 命令

```bash
python -m unittest discover -s tests -v      # 改完必须全绿
python scripts/check_guardrails.py --root .  # 提交前检查，钩子已接
git config core.hooksPath .githooks          # clone 后执行一次，钩子才生效
```

改 `plugin.py` 后重载，日志要有「麦麦寻人已加载：…」与「vX.Y.Z 加载成功」，且无 traceback。

## 判断标准

- 只有三类能当结论：指纹 `match`、视觉命中且她自己的帖子里真有这张、Grok 核到帖。`suspect` 只进参考区。
- 认人靠图：名字只负责找人，指纹负责定人。名字对上但翻不到这张，只能写「找到号了、最近没发这张」。
- 没找到时第一句就说没找到，每个来源只留一条带图；找到时话要短。
- 改结果解析或候选字段含义，`ENGINES_VERSION` 加一。缓存只存 `ok` 且有 best 的结果。

## 硬规则

- 只改本目录，不动 MaiBot 主程序。入口只用 `@Tool` / `@Command` / `@HookHandler`，不用 `@Action`。
- key、代理地址、群号只进 `config.toml`；仓库只提交 `config.example.toml`。文档、代码、Release 里的 `@handle` 一律用反引号包住。
- 候选图下载统一走 `download_image_multi`，且先过 `httpclient.is_public_url`。
- 不改 `Image.MAX_IMAGE_PIXELS`，用 `hashing.MAX_PIXELS` 控制解码。
- 部署到生产（拷贝、装依赖、重载、重启）先汇报并取得同意。
- 本文件 ≤ 60 行：新增一条必须同时给出检查，或删掉一条旧的。

排障从 [docs/agent-notes.md](docs/agent-notes.md) 的「排障顺序」开始：没加载看 manifest，指令没反应看正则，没图片看入站缓存，引擎全失败先怀疑代理。
