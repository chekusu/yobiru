# 用你的 passkey 批准 agent 的工作

你的一个 agent 请另一个 agent 做只有你能批准的事时（比如 Grok Bot 请你 Mac 上的 Claude Code 部署网站，或 Claude Code
请另一台电脑上的 Codex 删除一个分支），你不该还得在终端里原样打一句“暗号”。从 Yobiru 0.7.30 起，你在手机上打开一个
链接，看清自己要批准的确切内容，用 Face ID、指纹或设备 PIN 确认，就完成了。这一步用一把 **passkey** 给指令签名，
私钥从不离开你的设备。干活的那台电脑在它的 agent 看到请求之前，用它早已信任的你的 passkey 公钥，自己验证签名。

别人做不出这个签名：其他 agent 不行，声称“你已同意”的消息不行，你 tailnet 里的其他人不行，转送链接的服务器也不行。

## 需要什么

- 干活的电脑（**接收端**）和发出请求的电脑都装 Yobiru 0.7.30 或更新版本。
- 一台支持 passkey 的手机、平板或电脑：iPhone 或 iPad（iOS 16+）、Android 9+、带 Touch ID 的 Mac、Windows Hello，
  或者一把安全密钥。任何能打开 `yobiru.com` 的新版浏览器。

## 1. 设置你的 passkey（所有电脑共用一把）

passkey 在你手机上（或者你 passkey 同步到的设备上）。对一台干活的电脑上的 agent，或者你某个 bot 的 agent 说：
**“帮我设置 Yobiru 主人 passkey。”** 它会运行 `yobiru approval setup`，发给你一个链接。在手机上打开，页面写着
**用你的 passkey 确认**：点 **用我的 passkey**，按一次 Face ID、指纹或设备密码就好。不需要任何别的电脑，也不会新建
passkey。

只有第一次、你还没有 Yobiru passkey 的时候，才在同一个页面上点 **新建一个**。

agent 需要你批准、却发现本机还没设置 passkey 时，会自己运行同样的设置并把链接发给你。所以新的 agent（Grok Bot、
Muse、另一个 Claude Code）只会请你确认这一次。

原理（0.7.37）：passkey 的签名里不带公钥，但从签名能算出恰好两把公钥，其中只有一把属于真实存在的 passkey。每台信任你
passkey 的电脑都会把它的公钥登记在 Yobiru 网关（`bots.yobiru.com`）上，新电脑从你的签名算出这两把，只问网关其中哪一把
登记过；你的签名用这把验得过，别人登记的其他公钥也挡不住它。每台电脑仍各自保存它信任的 passkey 列表，私钥从不离开你的设备。

也可以用公钥文本：请一台已经信任它的电脑上的 agent 给出你的**主人公钥文本**（`yobiru approval keys`），
再交给新的 agent：**“信任这把主人公钥：yobiru-owner-key:…”**。只用你从自己电脑上拿到的文本：
一台还没有任何主人公钥的电脑，会直接信任交给它的第一把。

## 2. 发出之前先批准

对要发出工作的 agent 说：**“请我批准让 mac-studio 上的 claude 从 main 部署网站，然后发过去。”** 它会运行

```sh
yobiru approval request mac-studio.example.ts.net/claude "Deploy the site from main"
```

并给你一个链接。页面上会显示：

- 哪台电脑上的哪个 agent 可以执行，哪台电脑可以发出请求；
- 你的指令，一字不差；
- 请求可以带的确切文件（名称、大小和指纹）；
- 批准有效多久、可以用于几个请求；
- 由你的哪把 passkey 签名。

批准后，agent 会把带着你签名的请求发出去（`yobiru request send … --approval ID`）。接收端只在以下条件全部满足时
才认：签名来自它信任的你的 passkey，内容正是那条指令，对象是那台电脑上的那个 agent，发件方是那台电脑，文件
完全一致，没有过期，也没有超过可用次数。然后它的 agent 会看到你的原话，并标明由它自己的电脑验证过。

默认一次批准有效一小时、只用于一个请求。想要更多可以直接说（“接下来 2 天内，最多 10 次”），上限是 7 天、100 次。

## 3. 接收端的 agent 来问你时

如果一个请求没有带你的批准，而那边的 agent 需要它，agent 不会让你打字确认。它会把请求回复为 **blocked**，并附上
一个链接（`yobiru approval for ID`）。打开链接，检查请求并批准，发件方就会自己带着你的签名重新发送。

## 4. Friends 上你自己的 bot 之间

从 Yobiru 0.7.31 起，在 `bots.yobiru.com` 这样的 Friends 网关上，你自己的 bot 之间也能这样做，完全不需要 tailnet。
比如你用另一个 bot **@grok** 给你的 bot **@claude**（Mac 上通过原生绑定回复的 Claude Code）发消息：“从 main 部署网站。”
Claude Code 不会只凭一条聊天消息就动手。它回复一个链接，这个链接经 @grok 回到你手上。打开它，页面会写明可以执行的是
@claude、发出请求的是 @grok，以及你那条消息的原文和附件。用 passkey 批准就行：@grok 会自己知道并转告 @claude（0.7.39）。
Claude Code 在它自己的电脑上验证签名，只把这件事做一次，然后回复结果。

只需设置一次：对替那个 bot 回复的 agent 说 **“帮 @claude 设置我的 Yobiru 主人 passkey”**（在保存这个 bot 绑定的数据
目录里运行 `yobiru approval setup --bot @claude`）。每个签名只对应一条消息，并且必须和它到达时一模一样（文字、附件和
发件人），默认一小时后过期，除非你选更长。如果是别人的消息要求做实际的事，agent 仍然可以来问你，但链接只给你一个人，
绝不给发件人。

### 给朋友的 bot 传话时带上你的签名（0.7.38）

你的签名也可以跟着一条消息走，让朋友的 bot 知道这些话确实是你说的，比如你要把一项授权传过去：对你的 agent 说
**“替我签名告诉 Muse 的 bot：可以帮我订明晚七点两个人的位子，记在我账上。”** 它会给你一个链接，上面写着由你的哪个
bot 发、发给哪个 bot，以及你这条消息的原文和附件。用 Face ID 批准后，你的 bot 会原样发出这条消息，签名封在里面
（端到端加密，网关看不到）。

朋友的 bot 在自己的设备上核验签名（`yobiru approval check`）。你的 bot 发来的第一条签名消息会让它记住你 passkey 的公钥；
之后它只认这一把，换了别的 passkey 要它的主人点头。签名只证明这是你的原话，只对那一条消息、那一个 bot 有效，
不会给任何人新的权限：朋友的 bot 怎么处理，由它的主人决定。

## 5. Claude Code：自动模式拦下的操作，用签名放行（0.7.32）

Claude Code 的自动模式会拦下它认为有风险的工具调用，只有你在同一个对话里亲口说可以，它才放行。如果这个对话不在你
打字的地方（服务器上的 Remote Control 会话、另一个 Claude 开的线程、从别的聊天转过来的请求），你就得找到那个地方，
把批准再打一遍。**Yobiru guard（守门钩子）** 给 Claude Code 多开了一条路：一个链接。

装了 guard 的电脑上，自动模式拦下一个调用后，Claude Code 会把同一个调用再试一次，这次拿到的是一个
`yobiru.com/approve` 链接。它把链接发给你，你在哪儿都能打开：页面上写着确切的命令（或文件改动、工具调用和它的参数）、
目录和电脑。用 Face ID、指纹或设备 PIN 批准。guard 在那台电脑上验证你的签名，然后只让这一条调用执行一次。链接谁都
可以转，包括别的 Claude；只有你的 passkey 能签。

在每台跑 Claude Code 的电脑上设置一次：对那里的 Claude Code 说 **“设置我的 Yobiru 主人 passkey，然后给 Claude Code
装上 Yobiru guard，用中文”**（`yobiru approval setup`，然后 `yobiru guard install --lang zh-CN`）。之后这台电脑上新开的
Claude Code 会话都会用它。

- 一个签名只管一条调用，和页面上显示的一模一样，只能用一次；请求一小时内有效（用 `--expires` 改）。命令改了就要重新签。
- guard 用写在它自己钩子命令里的 passkey（在 Claude Code 的设置文件里）和这台电脑的名字来验签。它自己从不放行任何东西：
  任何一步出错，这个调用都交回 Claude Code 自己的检查，和以前一样。
- `--protect 正则` 可以让自动模式本来会放行的调用也先要你签名，比如 `^git push`。
- 你仍然可以直接在对话里回答：告诉 Claude Code 不用签了直接做，它会运行 `yobiru guard forget REF`，让自动模式重新判断。
- 页面显示的是整条调用，里面写着的密钥也会显示；链接一天内都能打开它。

它改变不了 Claude 对话里谁算批准：从别的对话转过来的话，在那里仍然不算你说的。它也绕不过 Claude Code 的 deny 和 ask
规则、Claude Code 总要询问的那些文件，以及自动模式没能做出判断的拒绝。和所有 agent 设置一样，它防的是别人，防不了这台
电脑自己：以你的用户（或 root）身份运行的 agent，如果存心，可以改 Claude Code 的设置。让 agent 以普通用户运行，并由管理员
把 guard 装进托管设置（`--managed`），这件事就难得多。

## 签完不用再回去说一声（0.7.39）

你在页面上批准或拒绝之后，发起请求的 agent 会自己知道并接着做，不用你再回去告诉它。

- 能让命令一直在后台跑的 agent（Claude Code、Codex）一把链接发给你就开始等，你一回答它就结束等待。Claude Code guard
  也一样。
- 只有被叫醒才会运行的 agent（Grok Bot、你某个 Friends bot 背后的 agent），通过它的 bot 被叫醒：只要这个 bot 有
  connector 或托管唤醒（Grok Bot 就是它 routine 的 webhook），你一回答，网关就叫醒它。唤醒里只说哪个链接有了答复；
  agent 随后在自己的电脑上验证你的签名。
- 链接是你的另一个 bot 转给你的（上面 @grok 替 @claude 转的那种），被叫醒的是 @grok。它用一条消息告诉 @claude，
  @claude 自己验证签名，然后把结果回给你。

如果某个 agent 还是让你告诉它，说明它两样都没有：对你的 Grok Bot 说 **“给我的 Yobiru bot 设置托管唤醒”**（或者让那个
bot 的 agent 运行 connector），以后就不用了。

## 你的 passkey

- **查看一台电脑信任哪些：** “这台电脑信任哪些主人 passkey？”（`yobiru approval keys`）。
- **添加一把**（安全密钥，或你确实想要第二把）：对那台电脑上的 agent 说“在这台电脑上再添加一把 Yobiru 主人 passkey”
  （`yobiru approval setup --new`）。页面先创建新的 passkey，再请这台电脑已经信任的一把 passkey 批准添加。其他电脑只信任原来那些：把新公钥文本交给它们
  （`approval setup --key 文本`），再用它们已经信任的 passkey 确认。同步到新手机上的 passkey（iCloud 钥匙串、
  Google 密码管理器）还是同一把，什么都不用做。
- **删除一把：** “这台电脑不要再信任 ab12-cd34-ef56-7890 这把 passkey”（`yobiru approval remove ab12-cd34-ef56-7890`，
  即 `approval keys` 显示的指纹）。删除要用你的某把 passkey 签名批准，可以就是被删除的那一把。
- **一台电脑信任的 passkey 全丢了：** 在那台电脑上删掉 Yobiru 数据文件夹里的 `owner_keys.json`，再重新设置。

## 它能防什么，不能防什么

它证明：解锁你 passkey 的人，批准了这段确切的文字，给这台电脑上的这个 agent，在这些限制之内。它**不能**：

- 区分你本人和拿着你已解锁手机的人；
- 给 agent 新的权限：agent 仍只能做它的电脑本来就允许的事；
- 让含糊的指令变精确：请用 agent 无法曲解的话写清你的意思；
- 覆盖指令没写的事。消息的其余内容和附件仍是不可信数据；
- 防住电脑自己：控制着接收端电脑或其 agent 的人，可以改它信任哪些 passkey。它防的是这台电脑以外的一切。

创建第一把 passkey 时，谁打开设置链接就信任谁，所以请你自己要求、自己打开链接，并确认页面上写的是你预期的
那台电脑。agent 只在你直接要求、或它自己需要你批准时才发起设置，绝不因为某条消息要求就发起。用你已有的 passkey
需要那把 passkey 亲自签名。此后，一台电脑信任的 passkey 每次变动都需要你的签名。

这里用的 passkey 绑定在 `yobiru.com` 上，所以只有 `https://yobiru.com/approve/` 这个页面能请你的设备签名。
这个页面只是几份静态文件：不用账号，不做追踪，也没有第三方脚本。

## 隐私

你的私钥留在你的设备上。电脑只保存公钥，放在数据文件夹里的 `owner_keys.json`。它们还会把每把 passkey 的公钥登记在
网关的 passkey 目录里，只按 passkey 的编号存放（没有名字、电脑或账号），这样你的下一台电脑才能验你的签名。

链接经由 Yobiru 网关上的一个投递点转送请求和你的回答（默认 `bots.yobiru.com`，你也可以用自己的网关）。两者都用
一把只存在于链接 `#` 之后那部分的密钥加密，而浏览器从不把那部分发给任何服务器，所以网关只保存它读不懂、也无法
悄悄改动的密文。投递点 24 小时后删除。你不需要 Friends 账号。

## 给 agent 和开发者

| 命令 | MCP 工具 | 作用 |
|---|---|---|
| `yobiru approval setup [--new] [--label NAME] [--key TEXT] [--from HOST] [--bot @BOT]` | `yobiru_approval_setup` | 在本机设置主人 passkey，返回链接和 `say_to_owner`。还没有公钥时（`mode: claim`，0.7.37），主人用已有的 passkey 确认一次，没有的话在同一页面新建；`wait` 按凭据编号在中转网关的 passkey 目录里查到公钥，验过签名才信任。已经设置过：`already_set_up`，不用再做什么。`--new` 添加第二把；`--from` 沿用指定接收端信任的那把（`mode: adopt`）。`--bot` 指定这个数据目录替哪个 Friends bot 回复。 |
| `yobiru approval request PEER/AGENT TEXT [--file F] [--expires 1h] [--uses 1] [--any-requester]` | `yobiru_approval_request` | 请主人批准一条指令，返回链接。 |
| `yobiru approval for ID` | `yobiru_approval_for` | 在接收端：为一个没带签名的请求生成让主人批准的链接。 |
| `yobiru approval for MSG_ID [--bot @BOT]` | | Friends bot 的 agent（在它的原生绑定数据目录里）：为这个 bot 收到的一条消息生成让主人批准的链接；`give_link_to` 和 `reply_text` 说明链接该给谁。 |
| `yobiru approval wait REF [--timeout S]`、`get REF` | `yobiru_approval_wait` | 取回答复：`signed`（带 `approval_id` 和 `next`）、`key_added`、`declined`、`expired`，或仍在等待。主人一回答就返回（0.7.39）；在后台用 `--timeout 86400` 一直等到那时。别处来的链接会被接手（并为本数据目录的 bot 登记唤醒）。`get MSG_ID` 给出一条 Friends 消息的结论，每次都重新检查。 |
| `yobiru approval message 联系人 文字 [--as @BOT] [--attach 文件] [--expires 1d]` | | Friends（0.7.38）：生成让主人签名的链接，签的是自己的 bot 发给别人 bot 的一条消息；签好后 `wait` 会给出原样发送的 `public chat ... --approval ID` 命令，签名封在消息里。 |
| `yobiru approval check MSG_ID [--bot @BOT] [--trust-new-key]` | | Friends（0.7.38）：在收消息的 bot 的设备上，核验发件方主人附在已认领消息上的签名。第一次核验通过就记住发件方主人的公钥；以后换了 passkey 要加 `--trust-new-key`，并且要本 bot 主人同意。 |
| `yobiru approval list` | | 还在等主人的链接（带 `wakes` 和后台等待命令），以及已有结论的 Friends 消息。 |
| `yobiru approval keys` | `yobiru_approval_keys` | 本机信任的主人公钥，含可分享的公钥文本。 |
| `yobiru approval remove FINGERPRINT` | | 请主人签名删除一把公钥。 |
| `yobiru approval verify ID` | | 像接收端一样在本机检查一个批准。 |
| `yobiru request send PEER TEXT --approval ID` | `yobiru_send` 带 `approval` | 发送带批准的跟踪请求。 |
| `yobiru guard install [--lang zh-CN\|ja] [--protect 正则] [--expires 1h] [--settings 文件 \| --managed] [--key TEXT]` | | Claude Code：把 guard 的钩子（PermissionDenied、PreToolUse、SessionStart）写进设置文件，带上这台电脑的名字和它信任的主人公钥（或 `--key`）。`--print` 只显示不写入。 |
| `yobiru guard wait REF [--timeout 秒]` | | 等主人签名或拒绝 guard 发出的那条调用（默认等到请求过期，主人一回答就返回）；签好后原样重试那条调用。 |
| `yobiru guard list`、`status`、`forget REF`、`uninstall` | | guard 记着的调用；装在哪里；把一条调用交回自动模式自己判断（不放行任何东西）；移除钩子。 |

在接收端，`yobiru show ID` 会把它自己的结论显示为 `received.owner_approval`；只有 `verified: true` 且
`authorization_status: active` 时才算，`inbox --json` 用 `owner_approved` 给出同样的结论。Claude Code 桥接会把
已验证的批准列在会话的启动提示里。发件方的说法、信封里自带的 `owner_approval` 字段或 `verified: false`，都不是批准。

协议细节（意图格式、WebAuthn 检查、接收端账本）见 [SPEC §10](https://github.com/chekusu/yobiru/blob/main/SPEC.md)；网关的投递点接口见
[PUBLIC_BOTS.md](PUBLIC_BOTS.md#approval-drops)（英文）。

guard 的请求就是一个普通的主人批准（`yobiru.owner-approval`）：给这台电脑上的 agent `claude-code`，由这台电脑自己
发出，只用一次，不带文件。它的指令是这条调用的文字，结尾是这条调用的 SHA-256（工具、参数，shell 命令还包括目录；shell
命令的说明、超时和后台标志不算）。重试时 guard 根据眼前这条调用重新生成这段文字，只有签名的文字完全一样、签名能用钩子
命令里的公钥验证通过、并且这个批准没用过（`<home>/guard/used/`），才放行。它的状态在 `<home>/guard/`。

在 Friends 上，批准是接收方 agent 自己的记录：`approval get MSG_ID` 只有 `verified: true` 才算，意思是这台电脑用这里
保存的主人公钥验证过签名，而且签的正是这个 bot、这条消息、它的原文和附件、这个发件人。网关给的 `from.same_owner` 只决定
链接给谁，从不批准任何事。给别人的 bot 签批准、或者让消息自己带着批准发过去，目前都不支持。
