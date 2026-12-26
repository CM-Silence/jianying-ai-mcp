# 动效研究记录 · 配方 1.14

这次要解决三个问题。一个观点需要两幅画面时怎样让人看出关系，换话题时怎样把注意力送回主讲，何时该让文字静下来。剪序、字幕读时和留存口径沿用[栏目编辑依据](series_research.md)。

## 方法与边界

实际打开以下教程正文或视频章节页，并对 48 段公开预览逐段解码抽帧。其中 [Remotion](https://www.remotion.dev/transitions/) 12 段、Mixkit 的 [Premiere 转场](https://mixkit.co/free-premiere-pro-templates/transitions/) 10 段、[Premiere 标题](https://mixkit.co/free-premiere-pro-templates/titles/) 14 段、[After Effects 转场及相关示例](https://mixkit.co/free-after-effects-templates/transitions/) 12 段。每段看开头、变化集中处及落稳画面，共取 11 个时点，最长取前 12 秒。以下只列影响实现的代表例。时间相对页面预览视频起点，网站替换预览后可能不同。只研究画面，不取模板、插图、配乐、字体文件或声音进工程。示例属于单件设计观察，无法说明留存因果。

## 从业者与教学资料

| 作者与原文 | 核对位置 | 适用边界与设计决定 |
| --- | --- | --- |
| Jacob Richardson、Ryan Plummer，[School of Motion](https://schoolofmotion.com/blog/six-essential-motion-design-transitions-tutorial) | Hard Cut、Cut on Action、Match Cut、跟随光标进入屏幕的示例 | 动效教学经验。两镜共享动作方向或物体时才做承接。缺共同动作的接话先检查姿势和气口，不在每个文件边界加转场。 |
| StudioBinder，[Scene Transitions Explained](https://www.studiobinder.com/videos/scene-transitions-explained/) | 章节页 6:43 匹配、10:24 擦除、12:16 前景遮挡、13:19 甩镜、16:02 声画错位 | 电影案例拆解。画面切换和声音边界可独立处理。主讲仍在说话时优先原声连续，快速运动限后景或画幅外侧，不把甩镜当口播默认。只核了章节讲解。 |
| Jitter Academy，[BM-05](https://help.jitter.video/en/articles/16072575-bm-05-match-cuts) | Step 1，Plan the shared element 及末段使用频率建议 | 软件教学经验。先确认延续的对象和方向，再连接前后构图。两幅图以共同基线相接，第二条原话出现后第一条留在原位。 |

## 预览里哪些动作有用

| 发布者与预览 | 时点 | 本片采用或舍弃的理由 |
| --- | --- | --- |
| Remotion，[Blur Slide](https://remotion.media/transitions/previews/blur-slide-transition-thumb-9b90dfb12cd2.mp4) 与 [Book Flip](https://remotion.media/transitions/previews/book-flip-transition-thumb-966ac30e1168.mp4) | 0.27–0.67 秒、0.10–0.67 秒 | 速度峰值后快速落稳。纸页的方向由边缘与投影交代，不再叠一次镜头推拉。 |
| Remotion，[Dissolve](https://remotion.media/transitions/previews/dissolve-transition-thumb-fa3919ebed8b.mp4) 与 [Swap](https://remotion.media/transitions/previews/swap-transition-thumb-549ff743a7bb.mp4) | 0.47–0.70 秒、0.10–0.67 秒 | 融合适合主体轮廓清楚的两镜，前后层交换适合有共同基线的对照。真人眼睛位置必须提前让出。 |
| Remotion，[Dreamy Zoom 与 Film Burn](https://www.remotion.dev/transitions/) | 约 0.33 秒、0.47 秒 | 白色高亮短暂占满画面。口播连续阅读时放弃整幅闪白，保留局部曝光和遮罩的做法。 |
| Mixkit，[Zoom](https://mixkit.co/free-premiere-pro-templates/zoom-transition-131/) 与 [In and Out Zoom](https://mixkit.co/free-premiere-pro-templates/in-and-out-zoom-transition-47/) | 0.88–1.00 秒、1.69–1.85 秒 | 乐器动作、球场运动能接住快速位移。移动方向不足的坐姿主讲只用两侧或静态切点。 |
| Mixkit，[Frame Split](https://mixkit.co/free-premiere-pro-templates/frame-split-transition-46/) 与 [Diagonal Multicolor](https://mixkit.co/free-premiere-pro-templates/diagonal-multicolor-transition-103/) | 0.77–0.83 秒、1.97–2.14 秒 | 白场和色条用于片头有冲击力。人脸与正在阅读的字留在中央时只借分离几何，不遮住中央。 |
| Mixkit，[Liquid Swipe](https://mixkit.co/free-premiere-pro-templates/liquid-swipe-left-to-right-transition-33/) 与 [Rough Shape](https://mixkit.co/free-after-effects-templates/rough-shape-transition-606/) | 0.08–0.87 秒、0.57–1.20 秒 | 用边缘速度和前后错层表达方向。轮廓变透明露出下一幅画，不引入整幅白底。 |
| Mixkit，[Grid Grow](https://mixkit.co/free-after-effects-templates/grid-grow-transition-609/) 与 [Swipe Blinds](https://mixkit.co/free-after-effects-templates/swipe-blinds-transition-601/) | 1.33–1.57 秒、1.75–2.00 秒 | 从局部露出新场景时，格子和百叶适合换后景。人物放在独立前景，手势不跟格子一起破碎。 |
| Mixkit，[Accented Banner](https://mixkit.co/free-premiere-pro-templates/accented-banner-lower-third-305/) 与 [Bar Transition Text](https://mixkit.co/free-after-effects-templates/bar-transition-text-625/) | 3.80–3.97 秒、1.97–2.05 秒 | 字和底板退场有先后。题签一组只做一次底板动作，原生文字单独可改，不做持续跳动。 |
| Mixkit，[Split Frame](https://mixkit.co/free-premiere-pro-templates/split-frame-opener-488/) 与 [Animated Text Box](https://mixkit.co/free-premiere-pro-templates/animated-text-box-title-198/) | 1.05–1.22 秒、0.63–2.00 秒 | 先建立遮罩边界再容纳文字。题签根据实字宽度决定可行性，宁可省略也不缩成难读小字。 |
| Mixkit，[Corporate Call Out](https://mixkit.co/free-after-effects-templates/transparent-corporate-call-out-835/) | 3.65–9.14 秒 | 稳定目标可以承受长指引，移动人物前方会持续遮挡。短时间只取样真实物体，取样跟踪失败留小窗。 |

## 冲突时怎么取舍

- 同一主题跨两段录音，连贯性优先。可用原声手柄和短接缝处理。只有信息关系改变，才考虑开新页。
- 对照关系仍在讲，保留共同参照。换到下一条判断才让素材页退场。条件 A 换到条件 B 只换背景，人物与对白不断。
- 给出确切证据、操作或读数时，优先看清信息。通用示意不替代证据。取色时让色票成为唯一动作。
- 编排可以用多种方式表达同一关系，观众一次只需要追踪一个重点。具体禁配见[配方与验收](series_motion.md)。这些都是编辑判断，未验证留存。
