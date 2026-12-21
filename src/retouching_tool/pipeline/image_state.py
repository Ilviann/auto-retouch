"""Owned read-only pixels with immutable source metadata and revisioned analysis."""

from dataclasses import dataclass
import math
import re

from ..errors import RetouchingError
from .definition import ContextSpec

RGB_FLOAT32_BYTES_PER_PIXEL = 3 * 4
PERSON_FOREGROUND = ContextSpec("person.foreground", 1)
EXPOSED_SKIN = ContextSpec("skin.exposed", 1)
FACE_REGIONS = ContextSpec("face.regions", 1, pixel_sensitive=False)
FACIAL_FEATURES = ContextSpec("face.protected_features", 1, pixel_sensitive=False)
MOTION_BLUR = ContextSpec("image.motion_blur", 1)
DEFOCUS_BLUR = ContextSpec("image.defocus_blur", 1)
MAX_FOREGROUND_GRID = 512


@dataclass(frozen=True)
class SourceMetadata:
    source_id: str
    exif: bytes = b""
    icc_profile: bytes = b""
    xmp: bytes = b""
    iptc: bytes = b""

    def __post_init__(self):
        if (not isinstance(self.source_id, str) or not self.source_id
                or any(type(value) is not bytes for value in (self.exif, self.icc_profile, self.xmp, self.iptc))):
            raise ValueError("Source metadata requires an identity and immutable EXIF/profile/XMP/IPTC bytes")


@dataclass(frozen=True)
class MotionEstimate:
    """A straight streak in oriented source pixels, or an explicit inconclusive measurement."""

    length_px: float | None
    angle_degrees: float | None
    patches: int
    reason: str = ""

    def __post_init__(self):
        if type(self.patches) is not int or not 0 <= self.patches <= 36:
            raise ValueError("Invalid motion sample count")
        if self.reason in ("insufficient detail", "ambiguous motion", "outside supported range"):
            if self.length_px is not None or self.angle_degrees is not None:
                raise ValueError("An inconclusive measurement cannot specify a motion kernel")
        elif (self.reason != "" or not self.patches
              or type(self.length_px) not in (int, float) or not 3 <= self.length_px <= 20
              or type(self.angle_degrees) not in (int, float) or not 0 <= self.angle_degrees < 180):
            raise ValueError("Invalid motion estimate")


@dataclass(frozen=True)
class DefocusEstimate:
    """Equivalent Gaussian sigma in native pixels, or a reason to leave the image alone."""

    radius_px: float | None
    reason: str = ""

    def __post_init__(self):
        if self.reason in ("insufficient detail", "no clear defocus", "inconsistent blur",
                           "directional motion", "outside supported range", "no detected faces"):
            if self.radius_px is not None:
                raise ValueError("An inconclusive measurement cannot specify a blur radius")
        elif self.reason != "" or type(self.radius_px) not in (int, float) or not .5 <= self.radius_px <= 5:
            raise ValueError("Invalid defocus estimate")


@dataclass(frozen=True)
class ImageStatistics:
    mean_luminance: float
    minimum: float
    maximum: float
    histogram: tuple[int, ...]
    clipped_low: int
    clipped_high: int
    pixel_count: int


@dataclass(frozen=True)
class PersonForegroundMask:
    """Binary row-major grid covering the entire oriented image rectangle."""

    width: int
    height: int
    labels: bytes

    def __post_init__(self):
        if (not all(type(n) is int and 1 <= n <= MAX_FOREGROUND_GRID for n in (self.width, self.height))
                or type(self.labels) is not bytes or len(self.labels) != self.width * self.height
                or self.labels.count(0) + self.labels.count(1) != len(self.labels)):
            raise ValueError("Person foreground requires a bounded binary grid")


@dataclass(frozen=True)
class ExposedSkinMask:
    """Full-frame oriented grid. Zero excludes a cell, 1 selects body and 2 selects face."""

    width: int
    height: int
    labels: bytes

    def __post_init__(self):
        if (not all(type(n) is int and 1 <= n <= 256 for n in (self.width, self.height))
                or type(self.labels) is not bytes or len(self.labels) != self.width * self.height
                or sum(self.labels.count(i) for i in (0, 1, 2)) != len(self.labels)):
            raise ValueError("Exposed skin requires a bounded grid of background, body and face labels")


@dataclass(frozen=True)
class FaceRegion:
    """Half-open oriented pixel bounds. Optional packed binary mask spans the rectangle, row-major MSB first."""

    left: int
    top: int
    right: int
    bottom: int
    mask_width: int = 0
    mask_height: int = 0
    mask: bytes = b""

    def __post_init__(self):
        if (not all(type(v) is int for v in (self.left, self.top, self.right, self.bottom,
                                            self.mask_width, self.mask_height))
                or not 0 <= self.left < self.right or not 0 <= self.top < self.bottom
                or type(self.mask) is not bytes or self.mask_width < 0 or self.mask_height < 0
                or bool(self.mask_width) != bool(self.mask_height)
                or len(self.mask) != (self.mask_width * self.mask_height + 7) // 8):
            raise ValueError("Invalid face rectangle or packed mask dimensions")


@dataclass(frozen=True)
class FaceRegions:
    regions: tuple[FaceRegion, ...]

    def __post_init__(self):
        if (type(self.regions) is not tuple or len(self.regions) > 256
                or not all(isinstance(item, FaceRegion) for item in self.regions)
                or sum(len(item.mask) for item in self.regions) > 512 * 1024):
            raise ValueError("Face regions exceed the supported context budget")


@dataclass(frozen=True)
class ProtectedFace:
    """Half-open detector box and five native-pixel polygons. Empty contours protect the box."""

    box: tuple[int, int, int, int]
    contours: tuple[tuple[int, ...], ...]

    def __post_init__(self):
        if (type(self.box) is not tuple or len(self.box) != 4
                or not all(type(n) is int and n >= 0 for n in self.box)
                or self.box[0] >= self.box[2] or self.box[1] >= self.box[3]):
            raise ValueError("Invalid protected face bounds")
        if (type(self.contours) is not tuple or len(self.contours) not in (0, 5)
                or any(type(p) is not tuple or len(p) < 6 or len(p) > 40 or len(p) % 2
                       or not all(type(n) is int and n >= 0 for n in p) for p in self.contours)):
            raise ValueError("Invalid facial feature polygons")


@dataclass(frozen=True)
class FacialFeatureMask:
    faces: tuple[ProtectedFace, ...]

    def __post_init__(self):
        if (type(self.faces) is not tuple or len(self.faces) > 256
                or not all(isinstance(face, ProtectedFace) for face in self.faces)):
            raise ValueError("Expected at most 256 protected faces")


@dataclass(frozen=True)
class ContextEntry:
    spec: ContextSpec
    producer_id: str
    producer_operation: str
    producer_version: int
    pixel_revision: int
    geometry_revision: int
    width: int
    height: int
    value: (ImageStatistics | MotionEstimate | DefocusEstimate | PersonForegroundMask | ExposedSkinMask
            | FaceRegions | FacialFeatureMask | tuple[float, ...])
    source_id: str = ""
    producer_settings_hash: str = ""
    confidence: float | None = None
    model_ref: str | None = None
    coordinates: str = "full-resolution-oriented-pixels"

    def __post_init__(self):
        if (self.confidence is not None and (not math.isfinite(self.confidence) or not 0 <= self.confidence <= 1)
                or self.coordinates != "full-resolution-oriented-pixels"):
            raise ValueError("Context confidence/coordinate convention is invalid")
        is_foreground = isinstance(self.value, PersonForegroundMask)
        if is_foreground != (self.spec == PERSON_FOREGROUND):
            raise ValueError("Person foreground context requires the versioned foreground mask payload")
        if isinstance(self.value, ExposedSkinMask) != (self.spec.key == EXPOSED_SKIN.key):
            raise ValueError("Exposed skin context requires a typed mask")
        if isinstance(self.value, ExposedSkinMask) and (self.spec != EXPOSED_SKIN or
                not isinstance(self.model_ref, str) or not self.model_ref):
            raise ValueError("Invalid exposed skin model or context version")
        if isinstance(self.value, FaceRegions) != (self.spec.key == FACE_REGIONS.key):
            raise ValueError("Face region context requires a typed payload")
        if isinstance(self.value, FacialFeatureMask) != (self.spec.key == FACIAL_FEATURES.key):
            raise ValueError("Facial feature protection requires a typed mask")
        if isinstance(self.value, MotionEstimate) != (self.spec.key == MOTION_BLUR.key):
            raise ValueError("Motion blur context requires a typed estimate")
        if isinstance(self.value, DefocusEstimate) != (self.spec.key == DEFOCUS_BLUR.key):
            raise ValueError("Defocus context requires a typed estimate")
        if isinstance(self.value, (MotionEstimate, DefocusEstimate)):
            expected = MOTION_BLUR if isinstance(self.value, MotionEstimate) else DEFOCUS_BLUR
            if (self.spec != expected or self.model_ref is not None
                    or type(self.confidence) not in (float, int)
                    or (self.confidence == 0) != bool(self.value.reason)):
                raise ValueError("Invalid blur estimate version, model or confidence")
        if isinstance(self.value, (ExposedSkinMask, FaceRegions, FacialFeatureMask, MotionEstimate, DefocusEstimate)) and (
                not all(isinstance(v, str) and v for v in (self.source_id, self.producer_id, self.producer_operation))
                or type(self.producer_version) is not int or self.producer_version < 1
                or not isinstance(self.producer_settings_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.producer_settings_hash)
                or not all(type(v) is int and v > 0 for v in (self.width, self.height))
                or not all(type(v) is int and v >= 0 for v in (self.geometry_revision, self.pixel_revision))):
            raise ValueError("Invalid context provenance or image dimensions")
        if isinstance(self.value, FaceRegions) and (self.spec != FACE_REGIONS
                or any(face.right > self.width or face.bottom > self.height for face in self.value.regions)):
            raise ValueError("Invalid face region provenance, version or bounds")
        if isinstance(self.value, FacialFeatureMask) and (self.spec != FACIAL_FEATURES
                or not isinstance(self.model_ref, str) or not self.model_ref
                or any(face.box[2] > self.width or face.box[3] > self.height
                       or any(max(p[::2]) >= self.width or max(p[1::2]) >= self.height for p in face.contours)
                       for face in self.value.faces)):
            raise ValueError("Invalid facial feature mask version, model or image coordinates")
        if not isinstance(self.value, (ImageStatistics, MotionEstimate, DefocusEstimate, PersonForegroundMask,
                                      ExposedSkinMask, FaceRegions, FacialFeatureMask)) and not (
                isinstance(self.value, tuple) and all(type(v) in (int, float) and math.isfinite(v) for v in self.value)):
            raise ValueError("Context payload must be immutable typed data")

    def compatible(self, state):
        """Stored outputs describe the producer's pixels in this image's coordinate frame."""
        return (self.source_id == state.metadata.source_id and self.geometry_revision == state.geometry_revision and self.width == state.width
                and self.height == state.height and self.pixel_revision <= state.pixel_revision)


@dataclass(frozen=True)
class ImageState:
    pixels: object
    metadata: SourceMetadata
    context: tuple[ContextEntry, ...] = ()
    pixel_revision: int = 0
    geometry_revision: int = 0
    representation: str = "linear-srgb-float32"

    @classmethod
    def from_pixels(cls, pixels, metadata, *, pixel_revision=0, geometry_revision=0, context=()):
        import numpy as np
        if any(type(revision) is not int or revision < 0 for revision in (pixel_revision, geometry_revision)):
            raise RetouchingError("IMAGE_REVISION_INVALID", "Image revisions must be nonnegative integers")
        array = np.asarray(pixels)
        if (array.dtype != np.float32 or array.ndim != 3 or array.shape[2] != 3
                or not array.shape[0] or not array.shape[1]):
            raise RetouchingError("IMAGE_REPRESENTATION_INVALID", "Expected nonempty H×W×3 float32 normalized linear-sRGB pixels")
        # Check strips instead of allocating a full-image validation mask.
        for start in range(0, array.shape[0], 64):
            strip = array[start:start + 64]
            if not np.isfinite(strip).all() or strip.min() < 0 or strip.max() > 1:
                raise RetouchingError("IMAGE_RANGE_INVALID", "Reference pixels must be finite and within [0, 1]")
        # A bytes-backed view cannot be made writable, unlike an owning ndarray
        # with only its writeable flag cleared. Never alias caller-owned memory.
        owned = np.frombuffer(array.tobytes(), dtype=np.float32).reshape(array.shape)
        return cls(owned, metadata, tuple(context), pixel_revision, geometry_revision)

    @property
    def width(self):
        return self.pixels.shape[1]

    @property
    def height(self):
        return self.pixels.shape[0]

    def entry(self, key):
        return next((entry for entry in self.context if entry.spec.key == key), None)
