"""
Duplicate detection: exact copies AND the same media in another quality.

Level 1 - exact copies (identical file, always safe):
  u2  same Telegram file (file_unique_id: copy / forward / re-send)
  f2  exact size + resolution + duration (video) / size + resolution (photo) /
      size + duration (audio, voice) / size + file name (document)
  o2  forwarded from the same original channel post

Level 2 - quality variants (same content, different resolution / bitrate):
  v3  video: same length + same shape + same picture (thumbnail fingerprint) or same title
  g3  GIF:   same length + same shape + same picture
  p3  photo: same picture fingerprint + same shape
  a3  audio: same title + same length (other bitrate)
  d3  file:  same name once quality words are removed (Movie.720p.mkv / Movie.1080p.mkv)

Safety vetoes (a variant is NEVER matched when):
  * titles carry different numbers (Episode 1 / Episode 2, Part 1 / Part 2, 2019 / 2023)
  * titles name different languages (Hindi / English)
  * both pictures are known and clearly different
  * a thumbnail is blank / one flat colour (a black first frame would match everything)

In a group of copies the BEST quality one is kept (ties: the oldest); see `plan()`.
"""
import hashlib
import io
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Optional, Set, Tuple

import config

FACTOR_NAMES = {
    "u2": "Same Telegram file",
    "f2": "Exact size + resolution/duration",
    "o2": "Forwarded from the same post",
    "v3": "Same video, other quality",
    "g3": "Same GIF, other quality",
    "p3": "Same photo, other size",
    "a3": "Same audio, other bitrate",
    "d3": "Same file, other quality",
}
EXACT_FACTORS = ("u2", "f2", "o2")

Fingerprint = Tuple[int, str]  # (hash, factor)

KINDS = ("video", "photo", "audio", "document", "animation", "voice", "video_note")
VARIANT_KIND = {"video": "v", "animation": "g", "photo": "p", "audio": "a", "document": "d"}
KIND_OF_CODE = {v: k for k, v in VARIANT_KIND.items()}
VARIANT_FACTOR = {"v": "v3", "g": "g3", "p": "p3", "a": "a3", "d": "d3"}
NEEDS_PICTURE = ("v", "g", "p")

# ------------------------------------------------------------------ text normalisation

_EXT_RE = re.compile(r"\.([a-z0-9]{2,5})$", re.I)
_URL_RE = re.compile(r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+)", re.I)
_TAG_RE = re.compile(r"[@#]\w+")
_SEP_RE = re.compile(r"[\W_]+", re.U)
_QUALITY_RE = re.compile(r"""\b(?:
    \d{3,4}\s?[pi] | [2-8]k | uhd | fhd | qhd | hd | sd | hq | lq | hdr(?:10)? | dv | dolby\s?vision |
    x\s?26[45] | h\s?26[45] | hevc | avc | av1 | vp9 | aac\d? | ac3 | eac3 | ddp?\d? | dts | atmos |
    opus | mp3 | flac | \d{2,3}\s?fps | \d{2,4}\s?kbps | 10\s?bit | 8\s?bit |
    web\s?dl | web\s?rip | web | hd\s?rip | br\s?rip | blu\s?ray | bd\s?rip | dvd\s?rip | dvd\s?scr |
    hdtv | hd\s?cam | cam\s?rip | cam | pre\s?dvd | rip | remux | proper | repack | uncut |
    e?subs? | esubs | msubs | org | original | print | compressed | encoded? | quality |
    low | high | medium | best | mobile | mob | full | version | ver |
    mkv | mp4 | avi | mov | webm | m4v | flv | wmv |
    \d+(?:\s\d+)?\s?(?:gb|mb|kb) |
    144 | 240 | 360 | 480 | 540 | 576 | 720 | 1080 | 1440 | 2160 | 4320
)\b""", re.X | re.I)
_LANGS = {
    "hindi": "hi", "hin": "hi", "english": "en", "eng": "en", "tamil": "ta", "tam": "ta",
    "telugu": "te", "tel": "te", "malayalam": "ml", "mal": "ml", "kannada": "kn", "kan": "kn",
    "bengali": "bn", "bangla": "bn", "marathi": "mr", "punjabi": "pa", "gujarati": "gu",
    "urdu": "ur", "spanish": "es", "french": "fr", "german": "de", "japanese": "ja", "jap": "ja",
    "korean": "ko", "kor": "ko", "chinese": "zh", "russian": "ru", "arabic": "ar", "turkish": "tr",
    "dubbed": "dub", "dub": "dub", "dual": "dual", "multi": "multi",
}
_GENERIC = {
    "vid", "video", "videos", "img", "image", "photo", "pic", "pxl", "mvimg", "file", "document", "doc",
    "movie", "telegram", "tg", "untitled", "new", "clip", "rec", "screen", "recording", "screenrecorder",
    "snapchat", "instagram", "insta", "reel", "reels", "tiktok", "download", "downloaded", "output",
    "final", "export", "wa", "audio", "voice", "song", "track", "music", "animation", "gif",
}
_RES_TAG_RE = re.compile(r"(?<!\d)(\d{3,4})\s?p(?![a-z])|(?<![a-z0-9])([248])k(?![a-z0-9])", re.I)
_EXT_FAMILY = {
    **dict.fromkeys(("mkv", "mp4", "avi", "mov", "webm", "m4v", "flv", "wmv", "3gp", "ts", "mpg", "mpeg"), "video"),
    **dict.fromkeys(("mp3", "m4a", "flac", "wav", "ogg", "opus", "aac", "wma", "alac"), "audio"),
    **dict.fromkeys(("zip", "rar", "7z", "tar", "gz"), "archive"),
    **dict.fromkeys(("jpg", "jpeg", "png", "webp", "heic", "gif", "bmp", "tiff"), "image"),
}


def split_ext(name: str) -> Tuple[str, str]:
    m = _EXT_RE.search(name or "")
    if not m:
        return name or "", ""
    return name[: m.start()], m.group(1).lower()


def ext_family(ext: str) -> str:
    return _EXT_FAMILY.get(ext, ext)


@dataclass
class TextKey:
    key: str = ""                       # normalised title, quality/language words removed
    numbers: frozenset = frozenset()    # episode / part / year numbers
    langs: frozenset = frozenset()      # language words found
    meaningful: bool = False            # enough real letters to trust it

    @property
    def hash(self) -> int:
        return _h("t:" + self.key) if self.meaningful else 0


def text_key(text: str) -> TextKey:
    if not text:
        return TextKey()
    s = _URL_RE.sub(" ", text.lower())
    s = _TAG_RE.sub(" ", s)
    s = _SEP_RE.sub(" ", s)
    langs = set()
    words = []
    for w in s.split():
        if w in _LANGS:
            langs.add(_LANGS[w])
        else:
            words.append(w)
    words = _QUALITY_RE.sub(" ", " ".join(words)).split()
    key = " ".join(words)
    numbers = frozenset(int(n) for n in re.findall(r"\d+", key))
    letters = sum(ch.isalpha() for w in words if w not in _GENERIC for ch in w)
    return TextKey(key, numbers, frozenset(langs), letters >= 4)


def res_tag(text: str) -> int:
    """Highest resolution written in a title: '...1080p...' -> 1080, '4K' -> 2160."""
    best = 0
    for m in _RES_TAG_RE.finditer(text or ""):
        if m.group(1):
            v = int(m.group(1))
            if 144 <= v <= 4320:
                best = max(best, v)
        else:
            best = max(best, {"2": 1440, "4": 2160, "8": 4320}[m.group(2)])
    return best


# ------------------------------------------------------------------ picture fingerprint

def _h(sig: str) -> int:
    return int.from_bytes(hashlib.blake2b(sig.encode(), digest_size=8).digest(), "big") >> 1


def picture_hash(data: bytes) -> Optional[int]:
    """64-bit difference hash of a (thumbnail) image. None when the picture is blank / flat."""
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im).convert("L")
            px = list(im.resize((9, 8), Image.Resampling.LANCZOS).tobytes())
            dp = list(im.resize((32, 32), Image.Resampling.BILINEAR).tobytes())
    except Exception:
        return None
    mean = sum(dp) / len(dp)
    std = (sum((p - mean) ** 2 for p in dp) / len(dp)) ** 0.5
    if std < config.MIN_PICTURE_CONTRAST:
        return None  # black / white / single-colour frame: says nothing about the content
    v = 0
    for r in range(8):
        row = px[r * 9: r * 9 + 9]
        for c in range(8):
            v = (v << 1) | (1 if row[c] > row[c + 1] else 0)
    ones = bin(v).count("1")
    if ones < 4 or ones > 60:
        return None  # almost no structure
    return v


def hamming(a: int, b: int) -> int:
    return bin((a ^ b) & 0xFFFFFFFFFFFFFFFF).count("1")


def hash_buckets(p: int) -> List[int]:
    """4 x 16-bit pieces: two hashes within 3 bits always share one piece (fast DB lookup)."""
    return [(i << 16) | ((p >> (16 * i)) & 0xFFFF) for i in range(4)]


def to_signed64(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def from_signed64(v: int) -> int:
    return v & 0xFFFFFFFFFFFFFFFF


def human_size(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit != "MB" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} GB"


# ------------------------------------------------------------------ media description

@dataclass(eq=False)
class MediaInfo:
    mid: int
    kind: str
    uid: str = ""
    size: int = 0
    width: int = 0
    height: int = 0
    duration: int = 0
    name: str = ""             # file name (with extension)
    caption: str = ""
    title: str = ""            # audio: "performer - title"
    thumb_id: str = ""         # small picture to fingerprint
    thumb_uid: str = ""
    origin: str = ""           # "chat:message" of the original post (forwards)
    phash: Optional[int] = None
    _text: Optional[TextKey] = field(default=None, repr=False)

    # ---- derived ----
    @property
    def vkind(self) -> Optional[str]:
        return VARIANT_KIND.get(self.kind)

    @property
    def ext(self) -> str:
        return split_ext(self.name)[1]

    @property
    def text_source(self) -> str:
        """The title used for matching: a meaningful title / file name first, else the caption."""
        stem = split_ext(self.name)[0]
        for cand in (self.title, stem):
            if cand and text_key(cand).meaningful:
                return cand
        if self.kind == "document":
            return stem
        return (self.caption or "")[:300]

    @property
    def text(self) -> TextKey:
        if self._text is None:
            self._text = text_key(self.text_source)
        return self._text

    @property
    def aspect(self) -> Optional[float]:
        return self.width / self.height if self.width and self.height else None

    @property
    def res(self) -> int:
        if self.width and self.height:
            return min(self.width, self.height)
        return res_tag(self.name) or res_tag(self.caption)

    @property
    def quality(self) -> Tuple[int, int, int]:
        """Bigger is better: (pixels, bytes per second, bytes)."""
        if self.kind in ("audio", "voice"):
            pixels = 0
        elif self.width and self.height:
            pixels = self.width * self.height
        else:
            r = self.res
            pixels = r * r * 16 // 9 if r else 0
        rate = self.size // self.duration if self.duration else 0
        return pixels, rate, self.size

    @property
    def label(self) -> str:
        if self.kind in ("audio", "voice") and self.duration and self.size:
            return f"{self.size * 8 // self.duration // 1000} kbps"
        r = self.res
        if r and self.kind in ("video", "animation", "document", "video_note"):
            return f"{r}p"
        if self.kind == "photo" and self.width and self.height:
            return f"{self.width}×{self.height}"
        return human_size(self.size)

    # ---- exact fingerprints ----
    def signatures(self) -> List[str]:
        sigs: List[str] = []
        if self.uid:
            sigs.append(f"u2:{self.uid}")
        if self.origin:
            sigs.append(f"o2:{self.kind}:{self.origin}")
        size = self.size or 0
        if size < config.MIN_FILE_SIZE:
            return sigs
        w, h, d = self.width, self.height, self.duration
        name = (self.name or "").strip().lower()
        if self.kind in ("video", "animation", "video_note"):
            if w and h and d:
                sigs.append(f"f2:{self.kind}:{size}:{w}x{h}:{d}")
        elif self.kind == "photo":
            if w and h:
                sigs.append(f"f2:photo:{size}:{w}x{h}")
        elif self.kind in ("audio", "voice"):
            if d:
                sigs.append(f"f2:{self.kind}:{size}:{d}")
        elif self.kind == "document":
            if len(name) > 3:
                sigs.append(f"f2:document:{size}:{name}")
        return sigs

    def fingerprints(self) -> List[Fingerprint]:
        return [(_h(s), s.split(":", 1)[0]) for s in self.signatures()]

    @property
    def hashes(self) -> List[int]:
        return [h for h, _f in self.fingerprints()]

    # ---- database record (live detection) ----
    def record_fields(self) -> Dict:
        out: Dict = {}
        vk = self.vkind
        if not vk:
            return out
        out["k"] = vk
        if self.duration:
            out["d"] = int(self.duration)
        if self.width and self.height:
            out["wd"], out["ht"] = self.width, self.height
        if self.size:
            out["s"] = self.size
        if self.phash is not None:
            out["p"] = to_signed64(self.phash)
            if vk == "p":
                out["b"] = hash_buckets(self.phash)
        src = self.text_source
        if self.kind == "document":
            src = (src + "." + self.ext) if self.ext else src
        if src:
            out["x"] = src[-160:] if self.kind == "document" else src[:160]
        th = self.text.hash
        if th and vk in ("a", "d"):
            out["n"] = th
        return out


def from_record(rec: Dict) -> Optional[MediaInfo]:
    kind = KIND_OF_CODE.get(rec.get("k", ""))
    if not kind or "m" not in rec:
        return None
    x = rec.get("x", "") or ""
    info = MediaInfo(mid=rec["m"], kind=kind, size=rec.get("s", 0) or 0, width=rec.get("wd", 0) or 0,
                     height=rec.get("ht", 0) or 0, duration=rec.get("d", 0) or 0)
    if kind == "document":
        info.name = x
    elif kind == "audio":
        info.title = x
    else:
        info.caption = x
    if rec.get("p") is not None:
        info.phash = from_signed64(int(rec["p"]))
    return info


# ------------------------------------------------------------------ building MediaInfo from messages

def _pick(msg):
    for t in KINDS:
        obj = getattr(msg, t, None)
        if obj:
            return t, obj
    return None, None


def _origin(msg) -> str:
    o = getattr(msg, "forward_origin", None)
    if o is not None:
        chat = getattr(o, "chat", None)
        mid = getattr(o, "message_id", None)
        if chat is not None and mid:
            return f"{chat.id}:{mid}"
    chat = getattr(msg, "forward_from_chat", None)
    mid = getattr(msg, "forward_from_message_id", None)
    if chat is not None and mid:
        return f"{chat.id}:{mid}"
    return ""


def _fill(info: MediaInfo, obj, kind: str):
    info.uid = getattr(obj, "file_unique_id", "") or ""
    info.size = getattr(obj, "file_size", 0) or 0
    info.width = getattr(obj, "width", 0) or 0
    info.height = getattr(obj, "height", 0) or 0
    dur = getattr(obj, "duration", 0) or 0
    info.duration = int(round(dur.total_seconds() if hasattr(dur, "total_seconds") else dur))
    info.name = getattr(obj, "file_name", "") or ""
    if kind == "video_note":
        info.width = info.height = getattr(obj, "length", 0) or 0
    if kind == "audio":
        perf = getattr(obj, "performer", "") or ""
        title = getattr(obj, "title", "") or ""
        info.title = f"{perf} - {title}".strip(" -") if title else ""


def from_aiogram(message) -> Optional[MediaInfo]:
    t, obj = _pick(message)
    if not t:
        return None
    info = MediaInfo(mid=message.message_id, kind=t, caption=getattr(message, "caption", "") or "",
                     origin=_origin(message))
    if t == "photo":  # aiogram: list of sizes, smallest first
        sizes = list(obj)
        if not sizes:
            return None
        _fill(info, sizes[-1], t)
        info.thumb_id, info.thumb_uid = sizes[0].file_id, sizes[0].file_unique_id
    else:
        _fill(info, obj, t)
        th = getattr(obj, "thumbnail", None)
        if th is not None:
            info.thumb_id, info.thumb_uid = th.file_id, th.file_unique_id
    return info if info.signatures() else None


def from_pyro(msg) -> Optional[MediaInfo]:
    if not msg or getattr(msg, "empty", False) or not getattr(msg, "media", None):
        return None
    t, obj = _pick(msg)
    if not t:
        return None
    info = MediaInfo(mid=msg.id, kind=t, caption=str(getattr(msg, "caption", "") or ""), origin=_origin(msg))
    _fill(info, obj, t)
    thumbs = [x for x in (getattr(obj, "thumbs", None) or []) if getattr(x, "file_id", None)]
    if thumbs:
        th = min(thumbs, key=lambda x: (getattr(x, "width", 0) or 0)) if t == "photo" else thumbs[0]
        info.thumb_id, info.thumb_uid = th.file_id, getattr(th, "file_unique_id", "") or th.file_id
    return info if info.signatures() else None


# ------------------------------------------------------------------ variant matching

def duration_close(a: int, b: int) -> bool:
    tol = max(1, min(5, int(max(a, b) * 0.002)))
    return abs(a - b) <= tol


def aspect_close(a: MediaInfo, b: MediaInfo) -> Optional[bool]:
    ra, rb = a.aspect, b.aspect
    if ra is None or rb is None:
        return None
    return abs(ra - rb) / max(ra, rb) <= config.ASPECT_TOLERANCE


def text_conflict(a: MediaInfo, b: MediaInfo) -> bool:
    ta, tb = a.text, b.text
    if ta.langs and tb.langs and ta.langs != tb.langs:
        return True
    if ta.meaningful and tb.meaningful and ta.numbers != tb.numbers:
        return True
    return False


def text_equal(a: MediaInfo, b: MediaInfo, fuzzy: bool = True) -> bool:
    ta, tb = a.text, b.text
    if not (ta.meaningful and tb.meaningful):
        return False
    if ta.key == tb.key:
        return True
    return fuzzy and SequenceMatcher(None, ta.key, tb.key).ratio() >= 0.92


def variant_match(a: MediaInfo, b: MediaInfo) -> Optional[Tuple[str, int]]:
    """Same content in another quality? -> (factor, distance) or None. Lower distance = surer."""
    ka = a.vkind
    if not ka or ka != b.vkind or a.mid == b.mid:
        return None
    if text_conflict(a, b):
        return None
    dist = hamming(a.phash, b.phash) if a.phash is not None and b.phash is not None else None
    if dist is not None and dist > config.PICTURE_VETO_DISTANCE:
        return None
    same_text = text_equal(a, b)
    vd = config.VIDEO_PICTURE_DISTANCE

    if ka in ("v", "g"):
        if not a.duration or not b.duration or not duration_close(a.duration, b.duration):
            return None
        if min(a.duration, b.duration) < config.MIN_VARIANT_SECONDS:
            return None
        shape = aspect_close(a, b)
        if shape is False:
            return None
        if ka == "g":
            ok = shape and dist is not None and dist <= config.PHOTO_PICTURE_DISTANCE + 1
            return ("g3", dist) if ok else None
        if shape is None:  # unknown shape: need both picture AND title
            return ("v3", dist) if same_text and dist is not None and dist <= vd else None
        if dist is not None and dist <= vd:
            return "v3", dist
        if same_text and (dist is None or dist <= vd * 2):
            return "v3", dist if dist is not None else vd
        return None

    if ka == "p":
        if not aspect_close(a, b) or dist is None:
            return None
        if dist <= config.PHOTO_PICTURE_DISTANCE:
            return "p3", dist
        if same_text and dist <= vd:
            return "p3", dist
        return None

    if ka == "a":
        if not text_equal(a, b, fuzzy=False):
            return None
        if not a.duration or not b.duration or not duration_close(a.duration, b.duration):
            return None
        return "a3", 0

    if ka == "d":
        if not text_equal(a, b, fuzzy=False) or len(a.text.key.replace(" ", "")) < 6:
            return None
        if ext_family(a.ext) != ext_family(b.ext):
            return None
        return "d3", dist if dist is not None else 0
    return None


def better(a: MediaInfo, b: MediaInfo) -> bool:
    """True if `a` should be kept instead of `b` (higher quality; tie -> older)."""
    qa, qb = a.quality, b.quality
    if qa != qb:
        return qa > qb
    return a.mid < b.mid


def exact_factor(a: MediaInfo, b: MediaInfo) -> Optional[str]:
    fb = dict(b.fingerprints())
    for h, f in a.fingerprints():
        if h in fb:
            return f
    return None


# ------------------------------------------------------------------ planning a clean (history)

@dataclass
class Decision:
    delete: MediaInfo
    keep: MediaInfo
    factor: str

    @property
    def upgrade(self) -> bool:
        """The kept copy is a different (better) file, not just an older identical one."""
        return self.factor not in EXACT_FACTORS


class _DSU:
    def __init__(self):
        self.p: Dict[int, int] = {}

    def find(self, x: int) -> int:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.p[rb] = ra
            else:
                self.p[ra] = rb


def exact_groups(items: Iterable[MediaInfo]) -> List[List[MediaInfo]]:
    """Identical files (u2/f2/o2) grouped together. Each group sorted oldest first."""
    dsu = _DSU()
    owner: Dict[int, int] = {}
    by_id: Dict[int, MediaInfo] = {}
    for it in items:
        by_id[it.mid] = it
        dsu.find(it.mid)
        for h in it.hashes:
            if h in owner:
                dsu.union(owner[h], it.mid)
            else:
                owner[h] = it.mid
    groups: Dict[int, List[MediaInfo]] = {}
    for mid, it in by_id.items():
        groups.setdefault(dsu.find(mid), []).append(it)
    out = [sorted(g, key=lambda x: x.mid) for g in groups.values()]
    out.sort(key=lambda g: g[0].mid)
    return out


def pictures_needed(reps: List[MediaInfo]) -> List[MediaInfo]:
    """Items whose thumbnail fingerprint is needed: only those that have a possible partner."""
    need: Dict[int, MediaInfo] = {}
    vids: Dict[str, List[MediaInfo]] = {}
    photos: Dict[int, List[MediaInfo]] = {}
    for it in reps:
        if not it.thumb_id or it.phash is not None:
            continue
        if it.vkind in ("v", "g") and it.duration >= config.MIN_VARIANT_SECONDS:
            vids.setdefault(it.vkind, []).append(it)
        elif it.vkind == "p" and it.aspect:
            photos.setdefault(round(it.aspect * 50), []).append(it)
    for lst in vids.values():
        lst.sort(key=lambda x: x.duration)
        for i, it in enumerate(lst):
            j = i + 1
            while j < len(lst) and duration_close(it.duration, lst[j].duration):
                if aspect_close(it, lst[j]) is not False:
                    need[it.mid] = it
                    need[lst[j].mid] = lst[j]
                j += 1
    for key, lst in photos.items():
        nxt = photos.get(key + 1, [])
        if len(lst) + len(nxt) > 1:
            for it in lst + nxt:
                need[it.mid] = it
    return sorted(need.values(), key=lambda x: x.mid)


def variant_clusters(reps: List[MediaInfo]) -> List[Tuple[List[MediaInfo], Dict[int, str]]]:
    """Complete-linkage clustering: an item joins a cluster only if it matches EVERY member
    (checked up to 12), so A~B and B~C never drags an unrelated C next to A."""
    clusters: List[List[MediaInfo]] = []
    factors: List[Dict[int, str]] = []
    idx_dur: Dict[Tuple[str, int], Set[int]] = {}
    idx_bucket: Dict[int, Set[int]] = {}
    idx_text: Dict[Tuple[str, int], Set[int]] = {}

    def candidates(it: MediaInfo) -> Set[int]:
        out: Set[int] = set()
        vk = it.vkind
        if vk in ("v", "g") and it.duration:
            for d in range(it.duration - 5, it.duration + 6):
                out |= idx_dur.get((vk, d), set())
        if vk == "p" and it.phash is not None:
            for b in hash_buckets(it.phash):
                out |= idx_bucket.get(b, set())
        if it.text.meaningful:
            out |= idx_text.get((vk, it.text.hash), set())
        return out

    def index(it: MediaInfo, ci: int):
        vk = it.vkind
        if vk in ("v", "g") and it.duration:
            idx_dur.setdefault((vk, it.duration), set()).add(ci)
        if vk == "p" and it.phash is not None:
            for b in hash_buckets(it.phash):
                idx_bucket.setdefault(b, set()).add(ci)
        if it.text.meaningful:
            idx_text.setdefault((vk, it.text.hash), set()).add(ci)

    for it in sorted(reps, key=lambda x: x.mid):
        if not it.vkind:
            clusters.append([it])
            factors.append({})
            continue
        best_ci, best_score, best_factor = None, None, ""
        for ci in sorted(candidates(it)):
            worst, fac, ok = -1, "", True
            for other in clusters[ci][:12]:
                m = variant_match(it, other)
                if not m:
                    ok = False
                    break
                fac = fac or m[0]
                worst = max(worst, m[1] if m[1] is not None else 0)
            if ok and (best_score is None or worst < best_score):
                best_ci, best_score, best_factor = ci, worst, fac
        if best_ci is None:
            clusters.append([it])
            factors.append({})
            index(it, len(clusters) - 1)
        else:
            clusters[best_ci].append(it)
            factors[best_ci][it.mid] = best_factor
            index(it, best_ci)
    return list(zip(clusters, factors))


def plan(groups: List[List[MediaInfo]], keep: str = "best", similar: bool = True) -> List[Decision]:
    """Decide what to delete. `groups` = exact_groups(...) (phash filled where needed).
    keep='best'   : the highest quality copy stays (ties: the oldest)
    keep='oldest' : the first post stays."""
    rep_of: Dict[int, List[MediaInfo]] = {g[0].mid: g for g in groups}
    reps = [g[0] for g in groups]
    clusters = variant_clusters(reps) if similar else [([r], {}) for r in reps]
    out: List[Decision] = []
    for members, facs in clusters:
        if keep == "oldest":
            keeper_rep = min(members, key=lambda x: x.mid)
        else:
            keeper_rep = members[0]
            for m in members[1:]:
                if better(m, keeper_rep):
                    keeper_rep = m
        keeper = rep_of[keeper_rep.mid][0]  # oldest copy of the winning file
        for m in members:
            vf = facs.get(m.mid) or facs.get(keeper_rep.mid) or VARIANT_FACTOR.get(m.vkind or "", "v3")
            for it in rep_of[m.mid]:
                if it is keeper:
                    continue
                factor = (exact_factor(it, keeper) or "u2") if m is keeper_rep else vf
                out.append(Decision(it, keeper, factor))
    out.sort(key=lambda d: d.delete.mid)
    return out
