# alex-ext

[alex-ext](https://github.com/open-alex/alex-ext) 是一个能在本机跑起来的 Go 插件和 Python 参考宿主。合成会话 `dm-one` 收到事件 `e1`，宿主确认事项 `r1` 已登记后，让插件模拟代发，审核通过后再模拟办理。所有写入都在临时目录中。这里没有接入通用 Workflow、真实私聊监听或 Alex 线上业务。

## 跑一次

准备 Git、Go 1.22+、Python 3.9+（含 sqlite3 和 asyncio）以及 Unix 环境（sh、mktemp、硬链接、文件锁和 Unix 流套接字）。首次构建需要联网下载 Go 模块。只需克隆这个仓库，无需账户或常驻服务。

```sh
git clone https://github.com/open-alex/alex-ext.git
cd alex-ext
sh run.sh
```

脚本检查、测试并构建插件，然后用[合成事件](driver/check.py)启动宿主。看输出表的第一行和“办理丢回执”一行。

|场景|代发|审核|提醒|办理|查证（发/提醒/办）|写入（发/提醒/办）|结果|
|---|---:|---:|---:|---:|---|---|---|
|正常通过|1|1|0|1|1/0/1|1/0/1|完成|
|办理丢回执|1|1|0|1|1/0/1|1/0/1|完成|

两次演示中，插件各写一笔代发和一笔办理。第二次即使丢了回复，宿主也能按原键查到办理结果。其他行的“已忽略”和“待办”展示了去重、拒绝和无法确认的情况。脚本会核对宿主记录与插件账本，全部符合预期才以 0 退出。

## 谁在运行

[alex-sdk](https://github.com/open-alex/alex-sdk) 是编译进插件的 Go 库。运行时，参考宿主每调用一个工具就启动一个独立的 `sample` 进程，经 MCP stdio 初始化、列出工具并调用。进程退出后，双方各自保留状态。

```mermaid
flowchart TD
    SDK["alex-sdk · Go 库"] -->|编译进| P["sample 插件进程"]
    H["参考宿主 · driver/host.py"] <-->|MCP stdio| P
    H --> D["state.db · 游标、待办、意图和回执"]
    P -->|读事件| E["stream.json"]
    P -->|按键读写| L["ledger · 模拟动作账本"]
    S["合成源 · 驱动或 live/source.py"] --> E
    S -.->|可选 wake/1| C["消费者 · live/consumer.py"]
    C -->|复用宿主调用与处理逻辑| H
```

普通拉取由驱动预置事件，宿主从已保存的游标读到流末尾就处理待办。[可选的实时示例](live/README.md)由源更新事件流，再用本机套接字唤醒消费者。消费者首次订阅只登记已有历史，收到信号或重连后仍用 `events_next` 补拉。通知只提示有变化，不携带事件或授权。

## 一件事怎样办完

以下是[参考宿主](driver/host.py)的正常路径。图中省略重复握手和后三个工具共有的 `"protocol":"0.1"` 参数。完整报文见 [SDK 协议](https://github.com/open-alex/alex-sdk/blob/main/PROTOCOL.md)。

```mermaid
sequenceDiagram
    participant H as 参考宿主
    participant P as sample 插件
    H->>P: manifest {}
    P-->>H: sample、协议 0.1 和能力清单
    H->>P: events_next cursor=""
    P-->>H: dm-one 的 e1，事项 r1，next="1"
    H->>P: events_next cursor="1"
    P-->>H: event=null，next="1"
    H->>H: 检查代发权限，保存意图
    H->>P: action_apply key=r1.send，向 room-one 模拟代发
    P-->>H: succeeded，回执 r1.send
    H->>P: action_lookup key=r1.send
    P-->>H: succeeded，返回目标和内容
    H->>H: 核对代发，审核本地证据，检查办理权限并保存意图
    H->>P: action_apply key=r1.apply，办理 r1
    P-->>H: succeeded，回执 r1.apply
    H->>P: action_lookup key=r1.apply
    P-->>H: succeeded，返回事项 r1 和回执 r1.apply
    H->>H: 逐项核对后标记完成
```

例如，办理时宿主传给 `action_apply` 的参数如下。插件核对本次授权后才会写账本。

```json
{"protocol":"0.1","key":"r1.apply","capability":"request.apply","correlation":"r1","input":{"request":"r1"}}
```

- **谁授权**　宿主核对清单，按本地策略给每次调用单独传入 `LAB_GRANT`。发现无需授权，收件用 `events.read`，代发或提醒用 `message.send`，办理用 `request.apply`，查证用 `receipt.read`。基础宿主固定允许收件和查证。事件本身不能授权、指定目标或提供审核证据。
- **什么会触发**　宿主按来源和事件 ID 去重，只有指定会话中已登记事项的 `live` 请求能新建待办。回显 `echo`、历史补拉 `backfill` 只记收件。同一事项重复催办也不会再建一次待办。
- **回复丢了怎么办**　插件在同一数据根按动作键去重。宿主发出前先记意图，按原键查证。查不到、结果未知或不匹配就保留待办，不盲目重发。明确拒绝则记录失败。

## 开发自己的插件

1. 参考 [sample.go](sample.go) 实现 [sdk.Plugin](https://github.com/open-alex/alex-sdk/blob/main/types.go) 的 `Manifest`、`Next`、`Apply`、`Lookup`，把事件读取和幂等写入接到自己的数据源。
2. 参考 [main.go](main.go) 调用 `sdk.Serve(os.Stdin, os.Stdout, p)`。标准输出留给协议。样例为每个绑定预建独立目录，宿主通过 `--data-root` 传入绝对路径。环境变量只模拟授权，不提供安全隔离。
3. 在仓库根目录用 `go build -o sample .` 单独构建，或运行下面的脚本看实际交互。单独启动插件时，它会等候标准输入上的 MCP 请求。

|入口|看什么|
|---|---|
|`sh live/run.sh`|[源](live/source.py)和[消费者](live/consumer.py)演示唤醒与恢复。末行 JSON 应有 `audited=20`，`writes` 和 `receipts` 均为 57|
|`sh compat/run.sh`（Go 1.25+）|[官方 MCP Go 客户端测试](compat/compat_test.go)从父模块构建插件，打印四个工具的实际响应，最后显示 `PASS`|

脚本禁用 Go workspace，共用 Go 模块缓存，其他临时状态各自隔离。每个入口联网跑过后，可在原命令前加 `GOPROXY=off` 离线复跑。

两个仓库已在 GitHub 公开，尚未发布版本标签。[go.mod](go.mod) 通过 Go 伪版本锁定 [SDK 提交 f985274](https://github.com/open-alex/alex-sdk/commit/f985274458b52cf21ae82b7db6eb301211933420)，[go.sum](go.sum) 记录校验和。项目采用 [Apache-2.0](LICENSE)，[兼容测试的依赖](compat/go.mod)各自保留原许可。
