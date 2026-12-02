import duplicate_detector as dd
from helpers import flat_bytes, frame, thumb_bytes

RES = {360: (640, 360), 480: (854, 480), 720: (1280, 720), 1080: (1920, 1080)}
BITRATE = {360: 60_000, 480: 110_000, 720: 250_000, 1080: 500_000}  # bytes per second


def video(mid, res, seed=1, dur=300, caption="", name="", uid=None, phash="auto"):
    w, h = RES[res]
    it = dd.MediaInfo(mid=mid, kind="video", uid=uid or f"uid{mid}", size=BITRATE[res] * dur + seed * 7 + mid,
                      width=w, height=h, duration=dur, caption=caption, name=name, thumb_id=f"t{mid}")
    if phash == "auto":
        it.phash = dd.picture_hash(thumb_bytes(frame(seed), res))
    else:
        it.phash = phash
    return it


def run(items, keep="best", similar=True):
    return dd.plan(dd.exact_groups(items), keep=keep, similar=similar)


# ------------------------------------------------------------------ pictures

def test_same_frame_other_resolution_is_close():
    base = dd.picture_hash(thumb_bytes(frame(7), 1080))
    for res in (360, 480, 720):
        other = dd.picture_hash(thumb_bytes(frame(7), res, quality=60))
        assert dd.hamming(base, other) <= 4, res


def test_different_frames_are_far():
    a = dd.picture_hash(thumb_bytes(frame(1), 720))
    for seed in range(2, 12):
        b = dd.picture_hash(thumb_bytes(frame(seed), 720))
        assert dd.hamming(a, b) > dd.config.VIDEO_PICTURE_DISTANCE, seed


def test_blank_thumbnail_is_ignored():
    assert dd.picture_hash(flat_bytes((0, 0, 0))) is None
    assert dd.picture_hash(flat_bytes((255, 255, 255))) is None
    assert dd.picture_hash(b"not an image") is None


def test_signed_roundtrip_and_buckets():
    v = (1 << 64) - 5
    assert dd.from_signed64(dd.to_signed64(v)) == v
    a = 0x0123456789ABCDEF
    b = a ^ 0b111  # 3 bits differ, all in the lowest piece
    assert set(dd.hash_buckets(a)) & set(dd.hash_buckets(b))


# ------------------------------------------------------------------ titles

def test_quality_words_are_removed():
    a = dd.text_key("Movie.Name.2023.720p.WEB-DL.x264.AAC.mkv")
    b = dd.text_key("Movie Name (2023) 1080p BluRay x265 10bit HEVC")
    assert a.key == "movie name 2023" and a.key == b.key and a.meaningful


def test_episode_and_language_vetoes():
    a, b = video(1, 720, caption="Show S01E01 720p"), video(2, 1080, caption="Show S01E02 1080p")
    assert dd.text_conflict(a, b)
    c, d = video(3, 720, caption="Movie Hindi 720p"), video(4, 1080, caption="Movie English 1080p")
    assert dd.text_conflict(c, d)


def test_res_tag():
    assert dd.res_tag("Film.1080p.mkv") == 1080
    assert dd.res_tag("film 4K HDR") == 2160
    assert dd.res_tag("episode 12") == 0


# ------------------------------------------------------------------ the user's case

def test_four_qualities_keep_1080p():
    items = [video(10, 360), video(11, 480), video(12, 720), video(13, 1080)]
    decisions = run(items)
    assert sorted(d.delete.mid for d in decisions) == [10, 11, 12]
    assert {d.keep.mid for d in decisions} == {13}
    assert all(d.factor == "v3" and d.upgrade for d in decisions)


def test_order_does_not_matter_1080p_first():
    items = [video(10, 1080), video(11, 360), video(12, 720), video(13, 480)]
    decisions = run(items)
    assert sorted(d.delete.mid for d in decisions) == [11, 12, 13]
    assert {d.keep.mid for d in decisions} == {10}


def test_keep_oldest_policy():
    items = [video(10, 360), video(11, 480), video(12, 1080)]
    decisions = run(items, keep="oldest")
    assert sorted(d.delete.mid for d in decisions) == [11, 12]
    assert {d.keep.mid for d in decisions} == {10}


def test_exact_copies_plus_variants():
    # two identical 360p uploads (same Telegram file) and one 1080p
    a = video(10, 360, uid="same")
    b = video(11, 360, uid="same")
    c = video(12, 1080)
    decisions = run([a, b, c])
    assert sorted(d.delete.mid for d in decisions) == [10, 11]
    assert {d.keep.mid for d in decisions} == {12}


def test_identical_copies_keep_oldest():
    decisions = run([video(10, 720, uid="x"), video(11, 720, uid="x"), video(12, 720, uid="x")])
    assert sorted(d.delete.mid for d in decisions) == [11, 12]
    assert all(d.keep.mid == 10 and d.factor == "u2" for d in decisions)


def test_similar_off_keeps_variants():
    assert run([video(10, 360), video(11, 1080)], similar=False) == []


def test_title_alone_matches_when_no_thumbnails():
    a = video(10, 480, phash=None, name="My.Trip.Goa.480p.mp4")
    b = video(11, 1080, phash=None, name="My Trip Goa 1080p.mp4")
    decisions = run([a, b])
    assert [(d.delete.mid, d.keep.mid) for d in decisions] == [(10, 11)]


# ------------------------------------------------------------------ safety: must NOT match

def test_different_videos_same_length_not_matched():
    items = [video(10 + i, 720, seed=100 + i) for i in range(6)]
    assert run(items) == []


def test_black_thumbnails_same_length_not_matched():
    bp = dd.picture_hash(flat_bytes())
    items = [video(10, 360, phash=bp), video(11, 1080, phash=bp)]
    assert run(items) == []


def test_episodes_with_same_intro_frame_not_matched():
    a = video(10, 720, seed=5, caption="Show Episode 1")
    b = video(11, 1080, seed=5, caption="Show Episode 2")
    assert run([a, b]) == []


def test_different_length_not_matched():
    assert run([video(10, 360, dur=300), video(11, 1080, dur=320)]) == []


def test_different_shape_not_matched():
    a = video(10, 720)
    b = video(11, 1080)
    b.width, b.height = 1080, 1920  # portrait
    assert run([a, b]) == []


def test_complete_linkage_no_chaining():
    # A~B (close pictures) and B~C, but A and C are clearly different
    a = video(10, 720, phash=0x0F0F0F0F0F0F0F0F)
    b = video(11, 720, phash=0x0F0F0F0F0F0F0F0F ^ 0x3F)            # 6 bits from A
    c = video(12, 1080, phash=0x0F0F0F0F0F0F0F0F ^ 0x3F ^ 0x3F00)  # 6 bits from B, 12 from A
    decisions = run([a, b, c])
    groups = {}
    for d in decisions:
        groups.setdefault(d.keep.mid, set()).add(d.delete.mid)
    assert not any({10, 12} <= (s | {k}) for k, s in groups.items())


# ------------------------------------------------------------------ other kinds

def test_documents_by_name():
    a = dd.MediaInfo(mid=1, kind="document", uid="a", size=700_000_000, name="Interstellar.2014.720p.BluRay.mkv")
    b = dd.MediaInfo(mid=2, kind="document", uid="b", size=2_100_000_000, name="Interstellar 2014 1080p WEB-DL.mkv")
    c = dd.MediaInfo(mid=3, kind="document", uid="c", size=350_000_000, name="Interstellar.2014.480p.mkv")
    d_ = dd.MediaInfo(mid=4, kind="document", uid="d", size=900_000_000, name="Inception.2010.1080p.mkv")
    decisions = run([a, b, c, d_])
    assert sorted(x.delete.mid for x in decisions) == [1, 3]
    assert {x.keep.mid for x in decisions} == {2}


def test_documents_other_type_not_matched():
    a = dd.MediaInfo(mid=1, kind="document", uid="a", size=70_000, name="Annual Report 2024.pdf")
    b = dd.MediaInfo(mid=2, kind="document", uid="b", size=90_000, name="Annual Report 2024.zip")
    assert run([a, b]) == []


def test_audio_bitrates():
    a = dd.MediaInfo(mid=1, kind="audio", uid="a", size=128_000 // 8 * 200, duration=200, title="Artist - Song")
    b = dd.MediaInfo(mid=2, kind="audio", uid="b", size=320_000 // 8 * 200, duration=201, title="Artist - Song")
    decisions = run([a, b])
    assert [(x.delete.mid, x.keep.mid) for x in decisions] == [(1, 2)]
    assert a.label == "128 kbps"


def test_photos_other_size():
    big = dd.MediaInfo(mid=1, kind="photo", uid="a", size=400_000, width=2560, height=1440)
    small = dd.MediaInfo(mid=2, kind="photo", uid="b", size=90_000, width=1280, height=720)
    other = dd.MediaInfo(mid=3, kind="photo", uid="c", size=95_000, width=1280, height=720)
    big.phash = dd.picture_hash(thumb_bytes(frame(3), 1440, box=90))
    small.phash = dd.picture_hash(thumb_bytes(frame(3), 720, box=90))
    other.phash = dd.picture_hash(thumb_bytes(frame(4), 720, box=90))
    decisions = run([big, small, other])
    assert [(x.delete.mid, x.keep.mid) for x in decisions] == [(2, 1)]


def test_record_roundtrip():
    v = video(10, 720, caption="Goa trip vlog")
    rec = {"m": 10, **v.record_fields()}
    back = dd.from_record(rec)
    assert back.phash == v.phash and back.quality == v.quality and back.text.key == v.text.key
    assert dd.variant_match(video(11, 1080, caption="Goa trip vlog 1080p"), back)
