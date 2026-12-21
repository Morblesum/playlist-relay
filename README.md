# Playlist Relay

把 CSV 歌单中的曲目匹配到 Apple Music 中国区，用浏览器逐首添加到已有歌单。MIT · Python 3.9+ · 实验版

**当前验证范围**：已用独立 Chrome 登录，在三个已有歌单中完成小批量真实写入，并通过 Mac 音乐 App 回读。已测试断点恢复。部分标为「儿童不宜」的单曲没有行内播放按钮，但可通过正常歌单菜单添加。仅当专辑链接、单曲 ID、唯一标注行及公开搜索的曲名和艺人均匹配时尝试写入。回读成功只代表歌单中存在该曲。工具不更改内容设置，也不检测完整播放权限。尚未验证大规模无人值守运行，首次请只试一首。

## 1. 生成候选清单

下载源码并在项目目录中运行。匹配阶段只用 Python 标准库。输入 UTF-8 CSV，支持 BOM 和带引号的逗号。必填 Title、Artist、Playlist，Album 可选。每条记录对应一个目标歌单中的一首歌。

```csv
Title,Artist,Album,Playlist
Paper Moons,Example Quartet,Demo Sessions,Demo Mix
```

示例是虚构数据。换成自己的曲目后运行：

```sh
python3 relay.py plan songs.csv --output review.csv --limit 30 --interval 2
```

默认取前 10 行。每次搜索会将曲名和首位艺人发给 music.apple.com。程序只读公开搜索结果中带有曲名、艺人和单曲编号的链接，统一大小写、空格、常见版本标点和 Unicode，并识别合作艺人的逗号、& 和曲名末尾的 feat. 写法。不会自动接受翻唱、近似曲名或不同署名。搜索结果不完整，未找到不代表下架。临时网络错误最多请求三次，遇到 403 或 429 停止。输出文件已存在时不会覆盖。

用文本编辑器或按纯文本导入 CSV 查看结果，避免表格软件执行外部数据中的公式。

| Status | 处理方式 |
| --- | --- |
| candidate | 曲名与艺人一致。打开 URL 核对专辑、原唱、现场版等信息 |
| ambiguous | 多个录音符合，使用 Search 列人工选择 |
| review / error | 检查搜索结果或网络后再试 |
| approved | 用户确认后手动填写，只有这些行可以进入写入流程 |

保留要写入的行，另存为 approved.csv。URL 应为中国区 HTTPS 专辑链接，带有指向单曲的 i 参数。AppleTitle、AppleArtist 保存网页实际署名。审核替代版本时请同时核对并更新这两列和 URL。两列均非空时，写入优先使用它们。不要使用来历不明的已批准文件。

## 2. 在独立浏览器中添加

需要可用的 Apple Music 账号、简体中文网页、同名且已有至少一首歌的目标播放列表。请先在 Apple Music 中创建并放入第一首歌。请使用支持 Playwright 的 Python 版本。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
python relay.py apply approved.csv --limit 1 --assisted
```

如已安装 Chrome 或 Edge，可跳过 playwright install chromium，在 apply 命令末尾加 --channel chrome 或 --channel msedge。独立浏览器不共享日常浏览器的会话。只在苹果页面登录。确认账号后在终端输入 APPLY。辅助模式定位曲目，你在网页中选择单曲的「更多 → 添加到歌单」，完成后按回车触发回读。去掉 --assisted 可试用自动菜单操作。--limit 限制本轮新增验证成功的数量。程序逐条操作，未调用私有 API，不会下载音频。

- 遇到 review recording 时不提交该曲，继续检查下一首。写入前核对目标歌单；同名冲突、无法读全歌单或找不到网页控件时可能中止。虚拟滚动和地区语言差异可能影响读取。核对依赖可见元数据，无法保证同名录音完全一致。
- 点击前记为 pending，回读成功后才记为 verified。网络中断可重跑同一命令。pending 会重新回读，仍未确认则停下。请先核对网页和设备上的同步结果，确认没有写入后才可手动移除对应的 pending 日志行再试。
- 浏览器会话和进度保存在用户目录下的 .playlist-relay/。单个目录只用于一个账号，进度键为歌单名称和苹果曲目 ID。不要并发执行，不要分享浏览器目录。更换账号前请退出浏览器并隔离原目录。
- 网页可能调整，身份验证、订阅要求和服务限制由苹果决定。遇到验证码请自行处理，遇到限流请停止并稍后重试。无需将密码、Cookie 或开发者密钥提供给项目维护者。

## 3. 给单曲点喜爱

只想标为「喜爱」时，输入 CSV 的 Playlist 列可以填 Favorites。按上述流程生成候选，核对并改为 approved 后执行：

```sh
python relay.py favorite approved.csv --channel chrome --limit 1
```

此命令只操作单曲的「个人收藏」按钮，忽略目标歌单名称，不创建播放列表。程序核对歌曲编号、曲名和歌手，已喜爱时跳过。刷新网页后仍显示撤销入口才报告 favorited，pending sync 表示尚未确认保存，设备端同步可能滞后，请在系统「喜爱歌曲」中复查。此模式不使用普通歌单的进度文件。

普通歌单遇到同名异曲时，默认报告 review title conflict 并继续。若已人工核对确实是两位不同歌手的作品，可在只含一条 approved 记录的文件上对 apply 使用 --allow-same-title。此选项仅放宽同名冲突检查。

## 开发与反馈

```sh
python3 -m unittest -v
```

测试只使用虚构样例和模拟对象。提交问题时附操作系统、浏览器版本、失败阶段和脱敏错误。请勿附真实歌单、账号、登录截图或浏览器状态。仓库采用文件白名单，新文件需先更新 .gitignore。

本项目独立开发，与 Apple 或音乐平台无隶属关系。

### 合作艺人和别名

匹配保留主唱和版本词，识别曲名末尾或版本标签前括号中的 feat.、ft.、featuring，合并重复署名，允许合作艺人改变顺序。不同录音编号依然需要核对。

可为 plan 添加 `--aliases aliases.json`，文件示例为 `{"Echo": "Example Quartet"}`。只填写已核实属于同一艺人的别名，直接映射到统一名称。映射只影响搜索结果的比较，不会自动批准或写入。Python 函数 local_recording 可比较两组（曲名、艺人、专辑、秒数），允许四秒内的时长差，专辑不同时还会检查常见版本词。

### 跨区查找国区发行版

运行 `python3 regions.py example.csv --output comparison.csv`。该命令只读取苹果公开曲库，按美区、日区、国区查询，向苹果提交歌名和艺人或自定义 Query。输入可另加 Seconds 列（原曲秒数，容差 4 秒）。输出文件必须尚不存在。

- Foreign 保留海外线索，同一编号只列一个地区。程序用海外曲目编号和最多三个艺人编号回查国区，每次查询最多取 200 项。
- 比较完整艺人名单时允许署名次序不同，保留版本词。只有唯一国区候选才填入 URL，需自行核对并将 Status 改为 approved 后才能进入原有写入流程。
- same ID 表示编号相同，metadata 表示元数据匹配。未使用 ISRC。公开目录可能不完整，未命中不能证明下架，候选也不保证当前账号可播放。
