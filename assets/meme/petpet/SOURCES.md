# 梗图模板素材来源

## 1. 旧项目移植（34 个）

来自旧机器人 `moudles/emoj_moudle/draw/`，母体未标注原始作者；
本次只复制模板素材，未复制 `avatar/`（真实用户头像）与 `result/`（历史产物）。

## 2. Petpet 扩充（15 个，2026-11-02）

来源：<https://github.com/Dituon/petpet-templates>（通过 jsDelivr 拉取）。
每个模板目录保留原始 `data.json` 与帧图，坐标可直接追溯。

| 指令 | 模板 key |
|------|----------|
| 讲课 | `teach` |
| 警察 | `police` |
| 寻狗启事 | `lost_notice` |
| 恐龙 | `dinosaur` |
| 采访 | `interview` |
| 举高高 | `lift` |
| 玩 | `play` |
| 啃 | `bite` |
| 挠头 | `scratch_head` |
| 抱 | `twist` |
| 踢球 | `kick_ball` |
| 垃圾 | `garbage` |
| 大锤 | `hammer` |
| 么么 | `jiujiu` |
| 唱片 | `record` |

## 2.1 第二批（6 个，2026-11-02）

| 指令 | 模板 key | 说明 |
|------|----------|------|
| 亲 | `kiss` | 双头像：发送者 + @对象 |
| 蹭蹭 | `rub` | 双头像；原名 `rub` 的数据别名含「舔」，为避免覆盖旧「舔」，正式名用「蹭蹭」，别名 `prpr` / `蹭一蹭` |
| 精神支柱 | `support` | 坐标盒旋转 337° |
| 举牌 | `hold` | 坐标盒旋转 9° |
| 一直 | `always` | 静态叠图（`0.png` + 两个头像位） |
| 加载中 | `loading` | 静态叠图（`0.png` + 头像位） |

> `always` / `loading` 使用 Petpet 数据版的 `0.png`；未采用 nonebot-plugin-petpet 里
> 依赖动态画布 / 模糊滤镜的另一套实现。

## 3. 版权说明

以上素材版权归原作者所有，本项目仅用于个人学习与娱乐；
如权利人认为不适，请联系删除对应目录，不影响其余模板运行。
