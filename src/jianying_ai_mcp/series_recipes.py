"""Editorial policy for a recurring show. No file access, rendering or model calls."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


VERSION = "1.14"
Content = Literal["decision", "tutorial", "case", "correction", "demo"]
Role = Literal["question", "claim", "evidence", "condition", "step", "result", "myth", "operation", "cta"]
Rights = Literal["cleared", "unknown", "denied"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True,
                              hide_input_in_errors=True)


class Fact(Record):
    """One complete utterance. Cue numbers are one-based and inclusive in the source SRT."""

    role: Role
    source_id: str = Field(min_length=1)
    first: int = Field(ge=1)
    last: int | None = Field(default=None, ge=1)
    quote: str | None = Field(default=None, min_length=1)
    verified_readings: list[str] = Field(default_factory=list, max_length=20,
        description="可选。仅填本批 cues.txt 中复听确认的异文编号。没有把握时留空，不输入改写。")
    # A local grouping key, not screen copy. A topic can span several takes.
    topic: int | None = Field(default=None, ge=1, le=120,
                              description="本段在回答的具体问题编号。同题接话跨素材仍用同一号，按接话顺序提交。")
    # Source SRT cue numbers where the subject changes inside a complete fact.
    subtopics: list[int] = Field(default_factory=list, max_length=30,
                                 description="选段内部各新子主题第一条的源 SRT 编号，严格递增，首条不填。")


class SeriesFacts(Record):
    """The entire production-agent contract. No writable title, copy, layout, mix or permissions."""

    content_type: Content
    facts: list[Fact] = Field(default_factory=list, max_length=120)
    needs_cta: bool = False
    candidate_id: str | None = Field(default=None, pattern=r"^c[0-9a-f]{16}$",
        description="本批候选经逐项核对可直接填此编号，沿用原话和主题边界。手选 facts 时省略。")
    verified_readings: list[str] = Field(default_factory=list, max_length=20,
        description="仅在按编号采用候选时填入复听核准的异文编号。原字正确时省略。")

    @model_validator(mode="after")
    def one_form(self):
        if self.candidate_id:
            if self.facts or self.content_type not in ("decision", "tutorial") or self.needs_cta:
                raise ValueError("本批候选仅覆盖选择题或完整编号教程。请单独提交 candidate_id，或手选完整 facts")
        elif self.verified_readings:
            raise ValueError("手选事实请把 verified_readings 填在对应的 fact 内")
        return self


class SeriesJob(Record):
    intake_path: str = Field(min_length=1)
    form: SeriesFacts


class Source(Record):
    source_id: str = Field(min_length=1)
    source: str
    transcript_srt_path: str
    word_timing_path: str | None = None
    rights: Rights = "unknown"


class Visual(Record):
    """A reviewed insert bound to a specific source cue, not a keyword search result."""

    source: str
    source_id: str
    cue: int = Field(ge=1)
    anchor: str = Field(min_length=2)
    adds: str = Field(min_length=2)
    start_ms: int = Field(ge=0, default=0)
    end_ms: int | None = Field(default=None, gt=0)
    rights: Rights = "unknown"
    # Operation coordinates in the final canvas. No layout decisions in the facts form.
    protect: list[float] | None = None

    @model_validator(mode="after")
    def check_region(self):
        r = self.protect
        if r is not None and not (len(r) == 4 and 0 <= r[0] < r[2] <= 1 and 0 <= r[1] < r[3] <= 1):
            raise ValueError("protect 需为画布内的 [左,上,右,下] 归一化坐标")
        return self


class VisibleAction(Record):
    """A verified source event, independent of whether a suitable effect is available."""

    action: Literal["pour", "press", "turn"]
    at_ms: int = Field(ge=0)


class ProductFrame(Record):
    """A reviewed, unoccluded outline at one frame in the approved source, never a generated product."""

    at_ms: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    outline: list[list[float]] = Field(min_length=3, max_length=160)
    holes: list[list[list[float]]] = Field(default_factory=list, max_length=6)
    context_anchor: str = Field(min_length=2, max_length=24)
    event: VisibleAction | None = None


class BoardFrame(Record):
    """A real, pointed-at diagram in a wide shot. Corners start at the readable top left."""

    at_ms: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    anchor: str = Field(min_length=2, max_length=24)
    contact: list[float] = Field(min_length=2, max_length=2)
    heading: list[list[float]] = Field(min_length=4, max_length=4)
    details: list[list[list[float]]] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def check_planes(self):
        for corners in [self.heading, *self.details]:
            if len(corners) != 4 or any(len(p) != 2 for p in corners):
                raise ValueError("示意板每个区域需要四个角")
            for i, (x, y) in enumerate(corners):
                u, v = corners[(i+1) % 4]
                r, b = corners[(i+2) % 4]
                if (u-x)*(b-y) - (v-y)*(r-x) < .0005:
                    raise ValueError("从正读左上角顺时针标注可见的四个角，排除反向、过小和交叉的区域")
        return self


class Explanation(Record):
    """An editor's observable link between spoken words and a visual. Never displayed as copy."""

    kind: Literal["detail", "change", "alternatives", "division", "setting", "palette"]
    anchor: str = Field(min_length=2, max_length=24)
    detail: str = Field(min_length=3, max_length=100)
    at_ms: int | None = Field(default=None, ge=0)


class Illustration(Record):
    """Editor-reviewed visible action. It can illustrate speech but cannot prove a fact."""

    origin: Literal["provided", "jianying"]
    source: str = Field(min_length=1)
    resource_key: str | None = Field(default=None, pattern=r"^[0-9]{6,30}$")
    rights: Rights = "unknown"
    anchors: list[str] = Field(min_length=1, max_length=4)
    adds: str = Field(min_length=4, max_length=120)
    explains: Explanation | None = None
    # Bounds of the action throughout the selected range, in the upright source.
    subject_box: list[float] = Field(min_length=4, max_length=4)
    start_ms: int = Field(ge=0, default=0)
    end_ms: int | None = Field(default=None, gt=0)
    source_id: str | None = Field(default=None, min_length=1)
    cue: int | None = Field(default=None, ge=1)
    # Optional extra facts from the editor's reusable action catalogue.
    lead_anchor: str | None = Field(default=None, min_length=2, max_length=24)
    swatches: list[list[float]] = Field(default_factory=list, max_length=5)
    swatch_at_ms: int | None = Field(default=None, ge=0)
    motif: str | None = Field(default=None, min_length=2, max_length=24)
    point: list[float] | None = Field(default=None, min_length=2, max_length=2)
    product: ProductFrame | None = None
    board: BoardFrame | None = None

    def supports(self, role: str, *, legacy: bool) -> bool:
        """An incidental keyword in the hook, verdict or qualification never calls for stock."""
        if legacy:
            return role in ("claim", "condition", "evidence", "step", "result")
        if not self.explains:
            return False
        special = {"division": ("claim",), "setting": ("evidence",), "palette": ("condition", "evidence")}
        return role in special.get(self.explains.kind, ("evidence", "step"))

    @model_validator(mode="after")
    def check_action(self):
        x, y, r, b = self.subject_box
        if not (0 <= x < r <= 1 and 0 <= y < b <= 1):
            raise ValueError("subject_box 需为素材画面内的 [左,上,右,下] 归一化坐标")
        if any(not 2 <= len(a) <= 24 for a in self.anchors) or len(set(self.anchors)) != len(self.anchors):
            raise ValueError("anchors 需要不重复的原话短语，每个 2–24 字")
        if (self.source_id is None) != (self.cue is None):
            raise ValueError("指定原话位置时须同时填写 source_id 和 cue")
        if self.end_ms is not None and self.end_ms <= self.start_ms:
            raise ValueError("镜头可用区间的终点须晚于起点")
        if self.explains:
            use = self.explains
            if (use.anchor not in self.anchors or use.anchor not in self.adds
                    or use.detail not in self.adds or use.detail in use.anchor):
                raise ValueError("解释对象必须同时出现在 anchors 和 adds 中，新增细节须摘自 adds")
            if use.kind == "change":
                if use.at_ms is None or not self.end_ms or not self.start_ms < use.at_ms < self.end_ms:
                    raise ValueError("可见变化需要标出有效区间内的变化时码")
            elif use.at_ms is not None:
                raise ValueError("仅变化镜头需要额外的变化时码")
            if (use.kind == "alternatives") != bool(self.product):
                raise ValueError("两种呈现需要经核对的同一物件及场景，不能作为普通细节插入")
            if use.kind == "palette" and not self.swatches:
                raise ValueError("配色细节须有来自实物的已核对色样")
            if self.product and (use.anchor == self.product.context_anchor
                                 or self.product.context_anchor not in self.adds):
                raise ValueError("需在可见细节中分别标出两种呈现")
        if self.swatches and (len(self.swatches) < 3 or self.end_ms is None or
                              any(len(p) != 2 or not (x <= p[0] <= r and y <= p[1] <= b) for p in self.swatches)):
            raise ValueError("swatches 需要在核对帧内标记 3–5 个位于动作框内的实物色块坐标")
        if self.swatch_at_ms is not None and (not self.swatches or not self.end_ms
                                              or not self.start_ms <= self.swatch_at_ms < self.end_ms):
            raise ValueError("色样取帧必须对应已核对区间内的真实色块")
        if (bool(self.motif) != bool(self.point) or self.motif and
                (self.motif not in self.adds or not (x <= self.point[0] <= r and y <= self.point[1] <= b))):
            raise ValueError("物件接续需要两条可见细节中都写明 motif，并用 point 标出它在动作框内的位置")
        if self.product:
            obj = self.product
            if (not self.point or not self.end_ms or not self.start_ms <= obj.at_ms < self.end_ms
                    or (obj.event and not obj.at_ms < obj.event.at_ms < self.end_ms)
                    or len(self.anchors) < 2 or obj.context_anchor not in self.anchors
                    or self.swatches or self.lead_anchor
                    or any(not 3 <= len(ring) <= 160 for ring in obj.holes)
                    or any(len(p) != 2 or not (x <= p[0] <= r and y <= p[1] <= b)
                           for ring in [obj.outline, *obj.holes] for p in ring)):
                raise ValueError("产品轮廓必须在已核对的源区间和动作框内，并分别标出物件、场景两处原话")
        if self.board:
            obj = self.board
            if (self.motif or self.product or self.lead_anchor or self.swatches or obj.anchor not in self.anchors
                    or self.end_ms is None or not self.start_ms <= obj.at_ms < self.end_ms
                    or any(not (x <= p[0] <= r and y <= p[1] <= b)
                           for quad in [[obj.contact], obj.heading, *obj.details] for p in quad)):
                raise ValueError("示意板需要指向原片中同一帧、同一动作框的可见内容和对应原话，不能叠加其他动作")
        return self


class Music(Record):
    source: str
    rights: Rights = "unknown"
    resource_key: str | None = Field(default=None, pattern=r"^[0-9]{6,30}$")


class LibrarySound(Music):
    """Local Jianying catalogue receipt required for automated punctuation."""

    resource_key: str = Field(pattern=r"^[0-9]{6,30}$")


class SoundSample(Record):
    """One reviewed hit in a specific library recording. All clocks refer to that original."""
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_ms: int = Field(ge=0)
    impact_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def contains_action(self):
        if not (self.start_ms <= self.impact_ms < self.end_ms and 100 <= self.end_ms-self.start_ms <= 1800):
            raise ValueError("动作声须为已试听的 100–1800 毫秒片段，包含有效落点")
        return self


class ActionSound(LibrarySound):
    sample: SoundSample | None = None


ActionBank = dict[Literal["choice", "paper", "fold", "slide", "stamp", "shutter", "sample", "pour", "press", "turn"],
                  ActionSound]


class IllustrationCatalog(Record):
    """A local shelf of reviewed actions. Episode-specific cue numbers belong in Intake."""

    version: Literal[1]
    illustrations: list[Illustration] = Field(max_length=120)
    action_sounds: ActionBank = Field(default_factory=dict)

    @model_validator(mode="after")
    def reusable(self):
        if any(action.source_id for action in self.illustrations):
            raise ValueError("共用清单只填动作和原话短语，指定某条源字幕请写入本期进料")
        return self


class Measure(Record):
    source_id: str
    cue: int = Field(ge=1)
    label: str = Field(min_length=1, max_length=8)
    metric: str = Field(min_length=1, max_length=8)
    value: str = Field(pattern=r"^-?\d+(?:\.\d+)?$", max_length=9)
    unit: str = Field(min_length=1, max_length=4)
    period: str = Field(min_length=1, max_length=12)
    population: str = Field(min_length=1, max_length=12)


class Overrides(Record):
    """Editor-only fields in the local intake, separate from the agent's form."""

    recipe: str | None = None
    captions: Literal["plain", "focus"] | None = None
    picture: Literal["camera", "proof", "operation"] | None = None
    card: Literal["none", "compare"] | None = None
    motion: Literal["still", "pair_reveal", "speaker"] | None = None
    scene_motion: Literal["auto", "simple"] = "auto"
    motion_style: Literal["auto", "press", "optical", "stage", "workshop"] = "auto"
    motion_variant: int = Field(default=0, ge=0, le=65535)
    motion_pins: dict[str, str] = Field(default_factory=dict, max_length=15)
    illustration_policy: Literal["story", "legacy"] = "story"
    pace: Literal["original", "adaptive"] | None = None
    splice: Literal["auto", "cut"] = "auto"
    sound: Literal["voice", "ducked"] | None = None
    dialogue: Literal["auto", "original"] = "auto"


class Intake(Record):
    series: str = Field(min_length=1, max_length=80)
    episode: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    subject: str = Field(min_length=1, max_length=24)
    # Optional editorial brief. All anchors of one promise must survive together.
    required_terms: dict[Role, list[str]] = Field(default_factory=dict)
    # Existing local batch, or an explicit list for corrected SRTs and mixed permissions.
    batch_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # A direct request to cut these particular recordings is not a publication licence.
    batch_rights: Rights | Literal["local_edit"] = "unknown"
    include_jianying: bool = False
    source_subtitles: list[Source] = Field(default_factory=list)
    visuals: list[Visual] = Field(default_factory=list)
    illustrations: list[Illustration] = Field(default_factory=list, max_length=120)
    illustration_catalog_path: str | None = Field(default=None, min_length=1)
    measures: list[Measure] = Field(default_factory=list)
    music: Music | None = None
    accent: LibrarySound | None = None
    action_sounds: ActionBank = Field(default_factory=dict)
    overrides: Overrides = Field(default_factory=Overrides)

    @model_validator(mode="after")
    def one_source_of_truth(self):
        if bool(self.batch_id) == bool(self.source_subtitles):
            raise ValueError("请在本地 batch_id 和逐片 source_subtitles 中选一个")
        if not self.batch_id and self.batch_rights != "unknown":
            raise ValueError("逐片进料需逐片确认源素材权限")
        if self.include_jianying and self.batch_rights != "local_edit":
            raise ValueError("自动取材只用于本次明确请求的独立口播，既有进料沿用编辑清单")
        return self


@dataclass(frozen=True)
class Recipe:
    id: str
    content: Content
    order: tuple[str, ...]
    required: frozenset[str]
    # The evidence role also determines the publication handoff and the proof audit.
    proof: str
    purpose: str


def _recipe(content: Content, name: str, order: str, required: str, proof: str, purpose: str) -> Recipe:
    return Recipe(name, content, (*order.split(), "cta"), frozenset(required.split()), proof, purpose)


# Last applicable role closes. Only the CTA flag may add an invitation, always from source.
RECIPES = (
    _recipe("decision", "choice_first", "question claim evidence condition", "question claim evidence",
            "evidence", "先让观众认出两难，再给分工，用事实解释，收在适用条件"),
    _recipe("decision", "rule_first", "claim question condition evidence", "claim evidence",
            "evidence", "先给可执行判断，再交代选择和边界，用具体依据落地"),
    _recipe("decision", "boundary_first", "question claim condition evidence", "question claim evidence condition",
            "condition", "问题和判断后立即展开适用条件，收在另一选择的依据"),
    _recipe("decision", "test_first", "question condition claim evidence", "question claim evidence condition",
            "condition", "直接问答衔接困难时，先交代适用条件，再给判断和依据"),
    _recipe("tutorial", "goal_first", "claim question step evidence result condition", "claim step result",
            "result", "交代目标，按原顺序操作，以结果核验，补适用边界"),
    _recipe("tutorial", "task_first", "question step evidence result claim condition", "question step result claim",
            "result", "带着任务逐步做，对照结果，再讲可复用方法"),
    _recipe("case", "outcome_first", "result question evidence claim condition", "result evidence claim",
            "evidence", "先展示后果，回查案例证据，提炼带边界的经验"),
    _recipe("case", "trace_first", "evidence question result condition claim", "result evidence claim",
            "evidence", "从具体现场追到结果，给出条件，收在复盘判断"),
    _recipe("correction", "fix_first", "claim myth evidence condition", "myth claim evidence",
            "evidence", "先说正确做法，用反例划出误区边界"),
    _recipe("correction", "myth_first", "myth claim condition evidence", "myth claim evidence",
            "evidence", "明确提出误区，立即纠正，给出条件与反证"),
    _recipe("demo", "show_first", "result question operation evidence claim condition", "operation result claim",
            "operation", "先报可见结果，再完整展示操作，收在判断和限制"),
    _recipe("demo", "use_first", "question operation evidence result condition claim", "operation result claim",
            "operation", "进入使用场景，展示操作和结果，再交代谁适合用"),
)


@dataclass(frozen=True)
class Clip:
    role: str
    source: Source
    first: int
    last: int
    text: str
    start_frame: int
    end_frame: int
    cues: list[dict]
    requested: tuple[int, int] | None = None
    head_room: int = 0
    tail_room: int = 0
    topic: int | None = None
    subtopics: tuple[int, ...] = ()

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame

    def cue(self, source_id: str, number: int) -> dict | None:
        if self.source.source_id == source_id and self.first <= number <= self.last:
            return self.cues[number - self.first]
        return None


def repeat_cost(signature: dict, recent: list[dict]) -> int:
    return sum((3 - age) * sum(previous.get(k) == v for k, v in signature.items())
               for age, previous in enumerate(recent[:3]))


def rank_recipes(content: Content, clips: list[Clip], subject: str, recent: list[dict]) -> list[dict]:
    """Content and material fit precede recency. Python's stable sort leaves catalog order as final tie-break."""
    # A tutorial may alternate talking steps and protected operations. Never sort the two apart.
    roles_in_order = ["step" if content == "tutorial" and c.role == "operation" else c.role for c in clips]
    roles = set(roles_in_order)
    ranked = []
    for recipe in RECIPES:
        if recipe.content != content or not recipe.required <= roles or roles.difference(recipe.order):
            continue
        order = sorted(range(len(clips)), key=lambda i: recipe.order.index(roles_in_order[i]))
        if not order:
            continue
        first = clips[order[0]]
        # An unqualified false statement cannot be used as an opening hook.
        if first.role == "myth" and not any(x in first.text for x in ("误区", "误以为", "？", "?")):
            continue
        key = {"opening": first.role, "proof": recipe.proof,
               "closing": clips[order[-1]].role}
        # A decision test is a useful bridge when the question cannot cut directly to the answer.
        fit = 2 * int(subject in first.text) - int(recipe.id == "test_first")
        ranked.append({"recipe": recipe.id, "order": order, "purpose": recipe.purpose,
                       "signature": key, "fit": fit, "repeat": repeat_cost(key, recent)})
    return sorted(ranked, key=lambda item: (-item["fit"], item["repeat"]))
