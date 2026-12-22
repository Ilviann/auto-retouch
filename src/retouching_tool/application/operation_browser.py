"""Local discovery metadata and search. Only registered, active choices are listed."""

from dataclasses import dataclass
import re
import unicodedata

from ..pipeline.definition import OperationDescriptor, StageDefinition
from ..pipeline.guidance import Source, find_producer, inputs_for, producer_fix, target_text


SKIN = "Skin retouching"
TONE = "Exposure & tone"
COLOR = "Color"
BLUR = "Blur & focus"
DETAIL = "Detail filters"
ANALYSIS = "Masks & analysis"
TASKS = (SKIN, TONE, COLOR, BLUR, DETAIL, ANALYSIS, "Other")
RECENT_LIMIT = 12
OperationKey = tuple[str, int, str | None]


# Display copy belongs to the editor, outside processing and checkpoint identities.
# A new descriptor without curated copy is still browsable and searchable.
_COPY = {
    "retouch.alibaba_blemish_cleanup": (
        SKIN, "Repair small spots on detected faces or the full photo.",
        "acne pimples zits remove spots blemishes skin retouching"),
    "retouch.local_skin_tone_evening": (
        SKIN, "Even out patchy skin color while keeping brightness.",
        "uneven blotchy skin tones redness patchy complexion discolored colour"),
    "retouch.skin_shine_reduction": (
        SKIN, "Reduce bright reflections on face and body skin.",
        "oily forehead glare shiny face hot spots hotspots flash reflection sweaty skin specular highlights"),
    "retouch.alibaba_skin_tone_smoothing": (
        SKIN, "Smooth tones on faces, exposed skin or the full photo.",
        "soften skin uneven tone retouching smooth complexion patchy skin"),
    "retouch.iat_exposure": (
        TONE, "Adjust uneven lighting across different parts of a photo.",
        "backlit dim dark uneven light underexposed shadows brighten"),
    "core.auto_exposure": (
        TONE, "Correct overall brightness within a chosen limit in stops.",
        "too dark too bright dim underexposed overexposed brighten darken exposure"),
    "core.auto_levels": (
        TONE, "Set black and white points automatically for each photo.",
        "contrast flat washed out shadows highlights tonal range"),
    "core.portrait_exposure": (
        TONE, "Brighten or darken people while protecting the background.",
        "dim dark face faces backlit backlight bright subject underexposed overexposed portrait shadows"),
    "core.exposure": (
        TONE, "Shift the whole photo by a fixed number of stops.",
        "manual brighten darken dim exposure brightness ev"),
    "core.levels": (
        TONE, "Set black, white and midtone values by channel.",
        "manual gamma contrast black point white point rgb tonal range"),
    "core.shadows_highlights": (
        TONE, "Adjust dark and bright areas separately.",
        "contrast whites blacks lift shadows dark face backlit highlights too bright dim brighten exposure blown"),
    "retouch.auto_color_grade": (
        COLOR, "Apply a learned color and tone adjustment to the photo.",
        "grading colors colours color look csrnet"),
    "core.white_balance": (
        COLOR, "Remove a color cast automatically or sample a neutral area.",
        "warm cool yellow blue orange tint gray grey card neutral temperature wb colour"),
    "core.deblur_richardson_lucy": (
        BLUR, "Recover fine detail from slight missed focus.",
        "soft focus blurry blurred out of focus defocus auto defocus fuzzy photo"),
    "core.deblur_wiener": (
        BLUR, "Correct soft focus or straight motion blur.",
        "camera shake missed focus shaky blurry blurred picture movement defocus auto motion auto defocus streaks"),
    "retouch.deblur_restormer_defocus": (
        BLUR, "Reduce focus blur across the whole photo.",
        "soft focus blurry blurred out of focus defocus fuzzy"),
    "retouch.deblur_nafnet_reds": (
        BLUR, "Reduce motion blur with adjustable noise control.",
        "camera shake streaks shaky moving subject blurry blurred"),
    "retouch.deblur_restormer_motion": (
        BLUR, "Reduce streaks from camera shake or subject movement.",
        "motion blur streaks shaky moving subject blurry blurred"),
    "analysis.defocus_blur": (
        BLUR, "Estimate blur radius for Wiener or Richardson–Lucy.",
        "soft focus blurry out of focus defocus auto defocus measure detection analysis"),
    "analysis.motion_blur": (
        BLUR, "Measure streak length and direction for Wiener’s Auto motion.",
        "camera shake estimate shaky movement auto motion detection analysis"),
    "core.high_pass": (
        DETAIL, "Extract fine detail. Use Overlay blending to sharpen.",
        "sharpening crisp sharper texture sharpness high frequency clarity"),
    "core.low_pass": (
        DETAIL, "Soften fine texture across the whole photo.",
        "smooth gaussian blur low frequency soften detail smoothing"),
    "analysis.exposed_skin": (
        ANALYSIS, "Mark face and body skin for targeted edits.",
        "skin areas arms hands neck legs masks segmentation people select skin retouching"),
    "analysis.face_detection": (
        ANALYSIS, "Locate faces for targeted edits and protection.",
        "face boxes rectangles portraits detect people"),
    "analysis.image_statistics": (
        ANALYSIS, "Measure brightness, clipping and the luminance histogram.",
        "analysis check highlights shadows exposure contrast"),
    "analysis.person_foreground": (
        ANALYSIS, "Separate people from the background for later edits.",
        "subject human silhouette segmentation masks people"),
    "analysis.protect_facial_features": (
        ANALYSIS, "Mark eyes, brows and lips for protection during shine reduction.",
        "eyebrows mouth eyes lips masks face protection facial features facemesh"),
}


def _normalize(text):
    text = unicodedata.normalize("NFKD", text.casefold().replace("colour", "color"))
    return re.sub(r"[\W_]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


@dataclass(frozen=True)
class OperationEntry:
    descriptor: OperationDescriptor
    model_ref: str | None
    task: str
    summary: str
    aliases: str

    @property
    def key(self) -> OperationKey:
        return self.descriptor.operation, self.descriptor.version, self.model_ref

    def rank(self, query):
        title = _normalize(self.descriptor.title)
        if title == query:
            return 0
        if query in title:
            return 1
        model = _normalize(self.model_ref or "")
        if len(query) >= 3 and query.replace(" ", "") in model.replace(" ", ""):
            return 2
        if len(query) >= 4 and query.replace(" ", "") in title.replace(" ", ""):
            return 2
        fields = _normalize(f"{self.summary} {self.descriptor.description} {model}")
        if query in fields:
            return 3
        words = f"{title} {fields} {_normalize(self.aliases)}".split()
        terms = query.split()
        if all(any(word.startswith(term) for word in words) for term in terms):
            return 4
        # A phrase like "how to fix camera shake" should also find the repair
        # stages. Keep direct word matches ahead of these broader results.
        omit = {"a", "an", "and", "the", "how", "do", "i", "my", "is", "are", "on", "in", "from",
                "photo", "photos", "picture", "image", "fix", "reduce", "remove", "correct"}
        if len(terms) > 2:
            omit.add("to")
        meaningful = [term for term in terms if term not in omit]
        if meaningful and all(any(word.startswith(term) for word in words) for term in meaningful):
            return 5
        if query == _normalize(self.task):
            return 6
        return None


def operation_entries(descriptors):
    entries = []
    for desc in sorted(descriptors, key=lambda d: (d.title.casefold(), d.version, d.operation)):
        copy = _COPY.get(desc.operation, ("Other", desc.description, ""))
        for ref in sorted(desc.model_refs, key=str.casefold) or (None,):
            entries.append(OperationEntry(desc, ref, *copy))
    return tuple(entries)


def search_operations(entries, text):
    """Keep A–Z ties stable and let an exact name win over a related effect."""
    query = _normalize(text)
    if not query:
        return () if text.strip() else entries
    matches = [(rank, entry) for entry in entries if (rank := entry.rank(query)) is not None]
    return tuple(entry for _, entry in sorted(matches, key=lambda pair: pair[0]))


@dataclass(frozen=True)
class InsertionPlan:
    missing: tuple[str, ...]
    prerequisites: tuple[OperationEntry, ...]
    existing: Source | None
    fix: str
    target: str
    warning: str


@dataclass(frozen=True)
class ChoiceStatus:
    plan: InsertionPlan
    issue: str
    model_ref: str | None

    @property
    def readiness(self):
        notes = []
        if self.issue:
            notes.append(f"Starts off · {self.issue}")
        if self.plan.missing:
            notes.append("Needs " + ", ".join(self.plan.missing))
        return " · ".join(notes) or ("Files present · checked when added" if self.model_ref else "Ready")


def insertion_plan(entry, entries, stages, registry, index):
    """Offer only unambiguous required producers absent from this pipeline.

    Check the prefix at the insertion point. A disabled or misplaced instance
    should be located, never silently replaced or enabled.
    """
    sources = inputs_for(stages[:index], registry)
    available = {spec.key: spec for spec in sources}
    planned, missing = [], []
    existing = None

    def defaults(choice):
        desc = choice.descriptor
        return StageDefinition("new", desc.operation, desc.version, True,
                               tuple((p.name, p.default) for p in desc.editable_parameters), choice.model_ref)

    seen = set()

    def resolve(choice):
        nonlocal existing
        desc = choice.descriptor
        if choice.key in seen:
            return False  # Cycle or repeated unsatisfied requirement.
        seen.add(choice.key)
        complete = True
        required = desc.active_required_inputs(defaults(choice))
        for spec in required:
            if available.get(spec.key) == spec:
                continue
            options = [item for item in entries if spec in item.descriptor.provides]
            name = options[0].descriptor.title if len(options) == 1 else spec.key
            candidate = find_producer(stages, registry, spec, index)
            if candidate:
                existing = existing or candidate
                complete = False
            elif (len(options) != 1 or options[0].descriptor.changes_geometry
                  or options[0].descriptor.changes_pixels):
                complete = False
            else:
                producer = options[0]
                if resolve(producer):
                    planned.append(producer)
                    for output in producer.descriptor.provides:
                        available[output.key] = output
                else:
                    complete = False
            if name not in missing:
                missing.append(name)
        # A later prerequisite may have replaced an earlier version of a context.
        return complete and all(available.get(spec.key) == spec for spec in required)

    target, warning = target_text(entry.descriptor, defaults(entry), sources)
    complete = resolve(entry)
    fix = producer_fix(existing, stages, index, "this operation") if existing else ""
    return InsertionPlan(tuple(missing), tuple(planned) if complete else (), existing, fix, target, warning)


@dataclass(frozen=True)
class BrowserPreferences:
    favorites: tuple[OperationKey, ...] = ()
    recent: tuple[OperationKey, ...] = ()

    def with_recent(self, key):
        return BrowserPreferences(self.favorites, (key, *(k for k in self.recent if k != key))[:RECENT_LIMIT])

    def toggle(self, key):
        favorites = tuple(k for k in self.favorites if k != key) if key in self.favorites else (*self.favorites, key)
        return BrowserPreferences(favorites, self.recent)

    def to_json(self):
        return {"favorites": [list(k) for k in self.favorites], "recent": [list(k) for k in self.recent]}

    @classmethod
    def parse(cls, data, entries):
        known = {entry.key for entry in entries}

        def keys(raw):
            if not isinstance(raw, list):
                raise ValueError("Expected a list of operations")
            result = []
            for item in raw:
                if (not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], str)
                        or type(item[1]) is not int or not isinstance(item[2], (str, type(None)))):
                    raise ValueError("Expected operation, version and model in each saved choice")
                key = tuple(item)
                if key in known and key not in result:
                    result.append(key)
            return tuple(result)

        if not isinstance(data, dict):
            raise ValueError("Expected operation browser preferences")
        return cls(keys(data.get("favorites", [])), keys(data.get("recent", []))[:RECENT_LIMIT])
