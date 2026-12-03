# 分镜示例

按题材选分镜：

- `packaged-talk-template.json`：**骨架模板**。把 `media/` 换成自己的素材目录，把 `text` 和 `data` 换成新题材，就能产出同一包装风格的另一期。结构、字幕、分屏、转场、总结都已经按 `references/packaging-rules.md` 写好，不要删字段。
- `seller-shooting-script.json` 是 24 秒的卖家口播选材示例。
- `meigong-outsource-vs-inhouse.json` 保留了历史成片的剪点和总结结构，部分画面写法属于旧版。

## 跑一遍模板

卖家分镜样例的第 6–12 秒在全屏实拍上淡入三条透明论点，第 12–18 秒用上下分屏交代封箱动作。按本期原话更新素材路径和入出点，再用 `plan_video_script` 规划。用户上传视频有封箱画面时填 `layout.with.media`，缺镜时用示例里的 `stock.query`。网页库需要登录时打开一次性授权页，完成后继续取材。

```bash
# 1. 放入口播 media/talk.mp4 与至少 5 秒的场景 media/broll.mp4
# 2. 编译成分镜清单
jianying-ai-mcp compile-episode examples/episodes/packaged-talk-template.json \
  --media-root examples/episodes --mixdown --openfilm
# 3. 发布草稿
#    build_draft(manifest_path=..., dry_run=false)
```

写成 JSON 后也可以直接交给 `compile_episode(spec_path=..., media_root=...)`。

## 模板里每条规则对应哪一拍

| 规则 | 对应的拍 | 关键字段 |
| --- | --- | --- |
| 用实拍提出问题 | 第 1 拍 | `kind: "talk"` |
| 小节作为剪点标记 | 第 2、8 拍 | `chapter: "01 …"` |
| 上传场景做上下分屏 | 第 2 拍 | `layout.with.media` |
| 两个递进分句上下呈现 | 第 3 拍 | `caption: {"mode": "stack"}` |
| 全屏实拍上的透明分点 | 第 4 拍 | `point_overlay.items[].at` |
| 用全屏实景交代动作 | 第 5 拍 | `media` beat |
| 长句分块出现 | 第 6 拍 | `caption: {"mode": "blocks"}` |
| 整句结论自动用普通单句并放到下方 | 第 7 拍 | `caption: {"zone": "lower"}` |
| 总结卡片配原声 | 第 9 拍 | `role: "summary"` + `voice` |
| 片尾署名 | 第 10 拍 | `recipe: "end"` |

## 常见错误

| 写法 | 为什么不对 | 改成 |
| --- | --- | --- |
| 每个小节前插一张全屏 `chapter` 卡 | 只是把主讲的第一句话再说一遍，节奏被打断 | 在口播 beat 上写 `chapter` 字段 |
| 小节中途插全屏 `list` 卡 | 主讲被打断 | 全屏实拍加 `point_overlay` |
| 字幕缩小后难读 | 手机屏上分辨不清 | 保持字号，回听分句停顿 |
| 字幕固定 `transform_y: -0.43` | 压住主讲人的脸 | `caption_zone: "auto"` 或按拍指定 `zone` |
| 每两个切点都加转场 | 连续口播被转场打断 | `transitions: "auto"`，同机位硬切 |
| 无停顿的单句强行堆叠 | 观众会读错句意 | 保留 `single` |
| 总结写一段新口播 | 打断「卡片+原声」的收束感 | 总结卡 `voice` 用原素材人声 |
| `items[].at` 全填 0 | 要点一次性全出，和口播脱节 | 按 `时长 × 关键词前字数 ÷ 全句字数` 估 |
