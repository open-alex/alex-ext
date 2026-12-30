# alex-ext

一个可运行的 MCP stdio 样例。独立进程提供合成事件、本地模拟代发与办理、按键查证。所有操作只读写临时夹具。预留模块名 `github.com/open-alex/alex-ext`，未发布。

## 许可与来源

本包自有代码采用 [Apache-2.0](LICENSE)。可选的官方客户端联测依赖见[模块清单](compat/go.mod)和[校验和](compat/go.sum)。第三方模块源码未打包，其原许可和声明继续适用。

`local/alex-sdk` 中的 [go.mod](local/alex-sdk/go.mod)、[serve.go](local/alex-sdk/serve.go) 和 [types.go](local/alex-sdk/types.go) 逐字节取自 `github.com/open-alex/alex-sdk` 的 `v0.0.0-local.2` 源码包 `alex-sdk.zip` 顶层目录 `alex-sdk/`，同样采用 [Apache-2.0](LICENSE)。完整许可文本在本包根目录。三个文件的摘要与来源 ZIP 摘要见[锁文件](sdk.lock.json)。

## 解压后运行

进入本目录。基础要求为 Go 1.22+、sh、mktemp、Python 3.9+（含 sqlite3 和 asyncio），Unix 文件系统支持硬链接、文件锁和 Unix 流套接字。无需同级源码。只编译样例时用 Go 即可。

```sh
export GOWORK=off GOENV=off GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local
python3 -I -B tools/sdk.py check
go vet ./...
go test -count=1 -v ./...
out=$(mktemp -d)
go build -trimpath -o "$out/sample" .
sh run.sh
sh live/run.sh
```

|入口|验收方式|
|---|---|
|[基础驱动](driver/check.py) · `sh run.sh`|校验 SDK，执行 vet、5 项 Go 测试、构建，再跑 23 个黑盒场景。逐项对比 SQLite 与合成账本，包括预期拒绝、未决和重启|
|[通知驱动](live/check.py) · `sh live/run.sh`|20 个独立绑定。最后一行 JSON 的 audited 应为 20，writes 和 receipts 均为 57。blocked 是故障用例的预期输出|
|[官方客户端](compat/compat_test.go) · `sh compat/run.sh`|可选独立模块，Go 1.25+。预热 [go.sum](compat/go.sum) 对应的 9 个模块版本后离线运行。检查协商、四工具、错误与权限、同键重放和数据根隔离|

脚本从本目录构建，禁用 workspace、下载和工具链切换。基础和通知脚本使用空模块缓存。只有官方 MCP Go SDK v1.9.1 联测读取预存模块缓存，可事先设置 `GOMODCACHE`。测试数据逐例释放，构建缓存留在临时目录。各脚本应以 0 退出。测试环境变量不能限制不可信程序的系统访问。

## 运行边界

[入口](main.go)只从宿主启动参数接收既有目录的绝对路径。每个绑定单独预建一个可信合成数据根，放入 `stream.json`（Event 数组，空流为 `[]`），首次写入时创建 `ledger`。工作目录和 HOME 可随会话更换。登记、授权、进度和待办由宿主另存。不要从消息正文选择目录、授权或动作目标。

|用途|工具|启动方式|本次 LAB_GRANT|
|---|---|---|---|
|发现|tools/list 与 manifest|`"$out/sample"`|不传|
|收件|events_next|`"$out/sample" --data-root "$DATA_ROOT"`|events.read|
|模拟代发或提醒|action_apply|同上|message.send|
|模拟办理|action_apply|同上|request.apply|
|读回执|action_lookup|同上|receipt.read|

每次新进程通过 stdin、stdout 完成初始化与工具调用。[示例实现](sample.go)按授权域和动作键幂等写入，缺授权或能力不符时拒绝。无根目录时只能发现。标签只模拟单项授权，不能替代安全隔离。`LAB_FAULT` 仅供测试注入。数据契约是字符串 `0.1`，MCP 协商响应为 `2025-06-18`，插件软件版本为 `1.0.0`。完整线协议与测试向量随独立 SDK 提供。

[参考宿主](driver/host.py)与[通知消费者](live/consumer.py)均为测试替身。基础驱动固定收件和回执读取权，单独控制两类写入。实时驱动还测试撤销收件或查证权。审核只查本地登记的合成证据，消息中的同名字段无效。真实调度、订阅、授权、审核、进度和业务配置留在 Alex。

[本机通知接线](live/README.md)仅验证合成来源。断线重连主动补拉，连接持续但最后一次通知丢失时，需等下一次信号或重连。未验证真实上游、生产授权、外部动作、断电、多消费者或生产性能。

## 核验与更新 SDK

[go.mod](go.mod) 把未发布的 SDK 版本映射到包内 `./local/alex-sdk`。只有模块声明和两个运行文件。[锁文件](sdk.lock.json)记录版本、来源 ZIP 的 SHA-256 和三个文件各自的 SHA-256。[校验脚本](tools/sdk.py)的普通 check 核对包内副本和绑定。拿到 SDK ZIP 时，可按独立渠道提供的摘要先验来源，再逐字节核对两包。

```sh
# SDK_ZIP 指向任意位置的 SDK ZIP
python3 -I -B tools/sdk.py check "$SDK_ZIP"
```

更新时先在 SDK 增加 VERSION 的本地序号，验证并重新打包，保留顶层 alex-sdk 目录。从可信交付记录读取新包的 SDK_SHA256。在干净的扩展源码副本运行以下命令。更新会覆盖三个文件、锁文件和 require 版本。版本、清单或运行依赖范围变化时先复核。中断后可用同一来源重跑。更新后复核上游许可和声明，按新版本同步两包说明与总览。

```sh
python3 -I -B tools/sdk.py update "$SDK_ZIP" "$SDK_SHA256"
python3 -I -B tools/sdk.py check "$SDK_ZIP"
sh run.sh
sh live/run.sh
sh compat/run.sh
```

摘要能检测差异，不能证明来源可信。请勿手改包内副本。Go 的本地 replace 只在当前主模块生效，未来正式发布时需另行处理版本和依赖。
