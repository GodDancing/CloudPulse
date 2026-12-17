from __future__ import annotations

from app.services.apple_music import AppleTrack
from app.services.matcher import (
    album_is_title_wrapper,
    build_search_plans,
    decide_match,
    extract_version_tags,
    latinize_normalized,
    score_candidate,
    text_similarity,
)
from app.services.netease import NetEaseTrack


def test_version_tag_isolation_blocks_live_and_instrumental():
    source = NetEaseTrack(
        id="1001",
        title="晴天",
        artists=["周杰伦"],
        artist="周杰伦",
        album="叶惠美",
        duration_ms=269000,
    )
    live_cand = AppleTrack(
        id="am-live",
        title="晴天 (Live)",
        artist="周杰伦",
        album="2004 无与伦比演唱会",
        duration_ms=269500,
    )
    inst_cand = AppleTrack(
        id="am-inst",
        title="晴天 (伴奏)",
        artist="周杰伦",
        album="叶惠美",
        duration_ms=269000,
    )
    studio_cand = AppleTrack(
        id="am-studio",
        title="晴天",
        artist="周杰伦",
        album="叶惠美",
        duration_ms=269200,
    )

    assert score_candidate(source, live_cand) is None
    assert score_candidate(source, inst_cand) is None
    studio_score = score_candidate(source, studio_cand)
    assert studio_score is not None
    assert studio_score.score >= 95


def test_cross_script_pinyin_and_japanese_romaji_similarity():
    assert text_similarity("周杰伦", "Zhou Jie Lun") >= 0.9
    assert text_similarity("夜に駆ける", "Yoru ni Kakeru") >= 0.85
    assert latinize_normalized("東京") != ""


def test_alias_and_translated_name_match_high_confidence():
    source = NetEaseTrack(
        id="2002",
        title="向夜晚奔去",
        artists=["YOASOBI"],
        artist="YOASOBI",
        album="THE BOOK",
        duration_ms=261000,
        aliases=["夜に駆ける", "Into The Night"],
    )
    cand = AppleTrack(
        id="1534987654",
        title="夜に駆ける",
        artist="YOASOBI",
        album="THE BOOK",
        duration_ms=261100,
    )
    scored = score_candidate(source, cand, result_index=0)
    assert scored is not None
    decision = decide_match(source, [scored])
    assert decision.status == "matched"
    assert decision.best is not None
    assert decision.best.track.id == "1534987654"


def test_unrelated_artist_rejected_even_with_same_short_title():
    source = NetEaseTrack(
        id="3003",
        title="VOID",
        artists=["TOGENASHI TOGEARI"],
        artist="TOGENASHI TOGEARI",
        album="TOGENASHI",
        duration_ms=215000,
    )
    wrong_artist = AppleTrack(
        id="99999",
        title="VOID",
        artist="Completely Different Band",
        album="Other Album",
        duration_ms=215200,
    )
    assert score_candidate(source, wrong_artist) is None


def test_duration_cutoff_rejects_different_recording():
    source = NetEaseTrack(
        id="4004",
        title="Lemon",
        artists=["米津玄师"],
        artist="米津玄师",
        album="STRAY SHEEP",
        duration_ms=255000,
    )
    short_edit = AppleTrack(
        id="am-short",
        title="Lemon",
        artist="米津玄師",
        album="Lemon - Single",
        duration_ms=90000,
    )
    assert score_candidate(source, short_edit) is None


def test_ambiguity_routes_to_review():
    source = NetEaseTrack(
        id="5005",
        title="Starlight",
        artists=["Artist A"],
        artist="Artist A",
        album="Single",
        duration_ms=210000,
    )
    c1 = AppleTrack(id="1", title="Starlight (Radio Edit)", artist="Artist A", album="A", duration_ms=215000)
    c2 = AppleTrack(id="2", title="Starlight (Extended)", artist="Artist A", album="B", duration_ms=215200)
    s1 = score_candidate(source, c1, 0)
    s2 = score_candidate(source, c2, 1)
    assert s1 is not None and s2 is not None
    decision = decide_match(source, [s1, s2])
    assert decision.status == "review"


def test_album_wrapper_and_search_plans():
    assert album_is_title_wrapper("Lemon - Single", "Lemon") is True
    assert album_is_title_wrapper("STRAY SHEEP", "Lemon") is False
    assert "live" in extract_version_tags("Song (现场版)")

    track = NetEaseTrack(
        id="6006",
        title="命をくれよ (TV Size)",
        artists=["TOGENASHI TOGEARI"],
        artist="TOGENASHI TOGEARI",
        album="棘アリ",
        duration_ms=90000,
        aliases=["Give Me Life"],
    )
    plans = build_search_plans(track)
    queries = [p["query"] for p in plans]
    assert any("TOGENASHI TOGEARI" in q for q in queries)
    assert any("Give Me Life" in q for q in queries)


def test_real_world_japanese_kanji_romaji_context():
    """又三郎 - ヨルシカ should match Matasaburo - Yorushika using Japanese Romaji context."""
    source = NetEaseTrack(
        id="1850977722",
        title="又三郎",
        artists=["ヨルシカ"],
        artist="ヨルシカ",
        album="又三郎",
        duration_ms=227731,
    )
    cand = AppleTrack(
        id="1568980896",
        title="Matasaburo",
        artist="Yorushika",
        album="Matasaburo - Single",
        duration_ms=227700,
    )
    scored = score_candidate(source, cand, result_index=0)
    assert scored is not None
    decision = decide_match(source, [scored])
    assert decision.status == "matched"
    assert decision.best is not None and decision.best.score >= 95


def test_real_world_artist_bracketed_cv_credits():
    """桜高軽音部 should match 桜高軽音部 [平沢唯...(CV:...)] cleanly."""
    source = NetEaseTrack(
        id="459159116",
        title="Cagayake!GIRLS",
        artists=["桜高軽音部"],
        artist="桜高軽音部",
        album="Cagayake!GIRLS",
        duration_ms=250120,
    )
    cand = AppleTrack(
        id="311578992",
        title="Cagayake!GIRLS",
        artist="桜高軽音部 [平沢唯・秋山澪・田井中律・琴吹紬(CV:豊崎愛生、日笠陽子、佐藤聡美、寿美菜子)]",
        album="Cagayake!GIRLS - EP",
        duration_ms=250100,
    )
    scored = score_candidate(source, cand, result_index=0)
    assert scored is not None
    decision = decide_match(source, [scored])
    assert decision.status == "matched"


def test_real_world_chinese_false_pinyin_collision_blocked_and_exact_duration_relaxed():
    """九张机 must NOT collide with 换季 via Pinyin, and SHOULD find real 九张机 (d=24.3s)."""
    source = NetEaseTrack(
        id="2157969686",
        title="九张机",
        artists=["叶炫清"],
        artist="叶炫清",
        album="九张机",
        duration_ms=244483,
    )
    wrong_song = AppleTrack(
        id="1696292986",
        title="换季",
        artist="叶炫清",
        album="第几视角",
        duration_ms=254000,
    )
    real_song = AppleTrack(
        id="1631484136",
        title="九张机",
        artist="叶炫清",
        album="九张机 - Single",
        duration_ms=220200,
    )
    assert score_candidate(source, wrong_song) is None
    real_scored = score_candidate(source, real_song, result_index=0)
    assert real_scored is not None
    decision = decide_match(source, [real_scored])
    assert decision.status == "matched"
    assert decision.best is not None and decision.best.track.id == "1631484136"

    # Relaxed exact-identity slider (e.g. 90s) must auto-match 100% title+artist (32.9s),
    # while keeping fuzzy 85%-artist cover (88.2s) in review.
    from app.services.matcher import MatcherConfig

    wide_cfg = MatcherConfig(exact_title_max_duration_diff_sec=90.0)
    cmj_src = NetEaseTrack(id="cmj1", title="星河不可及", artists=["CMJ"], artist="CMJ", album="星河不可及", duration_ms=230153)
    cmj_am = AppleTrack(id="am-cmj", title="星河不可及", artist="Vicky宣宣 & CMJ", album="星河不可及 - Single", duration_ms=197209)
    cmj_scored = score_candidate(cmj_src, cmj_am, 0, wide_cfg)
    assert cmj_scored is not None
    assert decide_match(cmj_src, [cmj_scored], wide_cfg).status == "matched"

    cover_src = NetEaseTrack(id="dg1", title="我的一个道姑朋友", artists=["双笙（陈元汐）"], artist="双笙（陈元汐）", album="", duration_ms=284096)
    cover_am = AppleTrack(id="am-dg", title="我的一个道姑朋友 (女声版)", artist="元夕", album="", duration_ms=195939)
    cover_scored = score_candidate(cover_src, cover_am, 0, wide_cfg)
    if cover_scored is not None:
        assert decide_match(cover_src, [cover_scored], wide_cfg).status == "review"


def test_real_world_cross_title_bridge_and_tv_size_strictness_presets():
    from app.services.matcher import MatcherConfig

    # 1. Cross-title duration bridge (カタチのないもの -> Something Without Shape)
    nemo_src = NetEaseTrack(
        id="2102820500",
        title="カタチのないもの",
        artists=["涼海ネモ"],
        artist="涼海ネモ",
        album="カタチのないもの",
        duration_ms=180000,
    )
    nemo_am = AppleTrack(
        id="1718273112",
        title="Something Without Shape",
        artist="涼海ネモ",
        album="Something Without Shape - Single",
        duration_ms=180000,
    )
    strict_cfg = MatcherConfig.from_preset("strict")
    balanced_cfg = MatcherConfig.from_preset("balanced")
    loose_cfg = MatcherConfig.from_preset("loose")

    assert decide_match(nemo_src, [score_candidate(nemo_src, nemo_am, 0, strict_cfg)], strict_cfg).status == "review"
    assert decide_match(nemo_src, [score_candidate(nemo_src, nemo_am, 0, balanced_cfg)], balanced_cfg).status == "matched"

    # 2. TV/Anime Ver fallback (忘れてやらない-Anime Ver.- -> 忘れてやらない)
    kessoku_src = NetEaseTrack(
        id="2053710705",
        title="忘れてやらない-Anime Ver.-",
        artists=["結束バンド"],
        artist="結束バンド",
        album="結束バンド EXTRA MUSIC 3",
        duration_ms=152026,
    )
    kessoku_am = AppleTrack(
        id="1657318882",
        title="忘れてやらない",
        artist="kessoku band",
        album="結束バンド",
        duration_ms=223400,
    )
    assert score_candidate(kessoku_src, kessoku_am, 0, strict_cfg) is None
    assert decide_match(kessoku_src, [score_candidate(kessoku_src, kessoku_am, 0, balanced_cfg)], balanced_cfg).status == "review"
    assert decide_match(kessoku_src, [score_candidate(kessoku_src, kessoku_am, 0, loose_cfg)], loose_cfg).status == "matched"


def test_real_world_speed_tag_blocks_1_1x_and_sped_up():
    source = NetEaseTrack(
        id="9001",
        title="他还是那年的他",
        artists=["庄东茹（豆芽鱼）"],
        artist="庄东茹（豆芽鱼）",
        album="他还是那年的他",
        duration_ms=210000,
    )
    sped_up = AppleTrack(
        id="am-speed",
        title="他还是那年的他 (写作业版1.1x)",
        artist="庄东茹",
        album="他还是那年的他",
        duration_ms=210000,
    )
    assert score_candidate(source, sped_up) is None
    assert "speed" in extract_version_tags("夜,萤火虫和你 (0.8X)")
    assert "speed" in extract_version_tags("Nevada [Slowed + Reverb]")


def test_real_world_zutomayo_mirei_and_bare_feat_matches():
    # 1. ZUTOMAYO alias + cross-title bridge (嘘じゃない -> Truth In Lies)
    z_src = NetEaseTrack(
        id="2159057240",
        title="嘘じゃない",
        artists=["ずっと真夜中でいいのに。"],
        artist="ずっと真夜中でいいのに。",
        album="嘘じゃない",
        duration_ms=258600,
    )
    z_am = AppleTrack(
        id="1746027609",
        title="Truth In Lies",
        artist="ZUTOMAYO",
        album="Truth In Lies - Single",
        duration_ms=258600,
    )
    z_scored = score_candidate(z_src, z_am, 0)
    assert z_scored is not None
    assert decide_match(z_src, [z_scored]).status == "matched"

    # 2. 當山みれい -> MIREI
    m_src = NetEaseTrack(
        id="488388942",
        title="願い～あの頃のキミへ～",
        artists=["當山みれい"],
        artist="當山みれい",
        album="願い E.P.",
        duration_ms=340400,
    )
    m_am = AppleTrack(
        id="1538281338",
        title="願い〜あの頃のキミへ〜",
        artist="MIREI",
        album="願い E.P.",
        duration_ms=340400,
    )
    m_scored = score_candidate(m_src, m_am, 0)
    assert m_scored is not None
    assert decide_match(m_src, [m_scored]).status == "matched"

    # 3. Bare feat. suffix (Lightning Moment feat.fox capture plan -> Lightning Moment)
    f_src = NetEaseTrack(
        id="1313341399",
        title="Lightning Moment feat.fox capture plan",
        artists=["DJ OKAWARI", "fox capture plan"],
        artist="DJ OKAWARI / fox capture plan",
        album="Restore",
        duration_ms=230000,
    )
    f_am = AppleTrack(
        id="am-lm",
        title="Lightning Moment",
        artist="DJ OKAWARI & fox capture plan",
        album="Restore",
        duration_ms=230000,
    )
    f_scored = score_candidate(f_src, f_am, 0)
    assert f_scored is not None
    assert decide_match(f_src, [f_scored]).status == "matched"
