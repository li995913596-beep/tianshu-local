# 天书奇谈本地版

这是一个保存老旧 Flash 游戏「天书奇谈」的项目，现已包含基于 Python 3 标准库的本地模拟服务器、Ruffle WebSocket 套接字代理以及解密还原的高清场景/角色/特效资源，可在现代浏览器中直接登录、选角、进入高清地图行走与聊天。

## 快速开始

1. 克隆此仓库
2. 启动本地服务器（仅依赖 Python 3 标准库，无需安装第三方包）：
   - Windows 可直接双击 `start_server.bat`
   - 或在命令行运行：`python local_server.py`
3. 浏览器访问 `http://127.0.0.1:8080/`

服务器启动后会同时监听：
- `8080`：静态资源与客户端 HTTP 服务（内存级热修补 `GameWorld.swf` 以在 Ruffle 中直连加载高清地图分块，不修改磁盘原始 SWF）
- `7800`：本地游戏协议 TCP 服务
- `7801`：Ruffle `socketProxy` WebSocket 转发端口

## 已支持功能

- 账号登录（默认 `test` / `123456`）、区服列表、角色列表、创建/删除角色与本地持久化（`local_roles.json`）
- 选角全身立绘、8 大职业主角及 NPC/宠物/坐骑动画、动态聊天表情、战斗/场景特效与登录 BGM
- 高清地图分块流式加载与角色行走同步，聊天框支持切换已还原的高清地图：
  - `/map 180`（默认主城，14×14 高清分块）
  - `/map 146`（9×9 高清场景）
  - `/map 145`（9×9 高清场景）

## 目录说明

- `local_server.py` - 本地 HTTP / WebSocket 代理 / 游戏协议模拟服务器
- `start_server.bat` - Windows 一键启动脚本
- `Loading_0.9.43.648.swf` / `GameWorld.swf` / `MapClient_0.9.43.648.swf` - 游戏客户端核心 SWF
- `resource/` - 解密后的角色、特效、立绘、表情及高清地图分块资源
- `sound/` - 背景音乐资源

## 注意

- 页面已通过 `index.html` 引入 Ruffle nightly 并配置 `socketProxy`，无需额外安装 Flash 插件
- 若仅使用静态托管（如 GitHub Pages），无法运行 `local_server.py` 提供的本地游戏服务器连接
