"""Bounded, attributed transformation profiles; no inferred job default outfit."""
from __future__ import annotations
from .basic_profiles import PROFILE_FACTS

TEANA_JOB_ID = "public:Female Mage|Battle Mage#transformation:teana"
TEANA_ACTION_ID = "public-skill:Female Mage:1282"
BELLATRIX_SHA256 = "eb2324523499c9f5fa4b4b7adbfa0eb3f2c68e294ab7bf45763415a2e5e1d33e"
TEANA_BODY = "sprite/character/mage/effect/bellatrix/supergirl.img"
TEANA_SOURCE_URL = "https://wiki.dfo-world.com/index.php?title=Teana_Transformation&oldid=177025"
TEANA_EVIDENCE = (
    "Teana Transformation，公開頁1282／修訂177025／等級50／第一覺醒；"
    "明示變更 Basic/Dash/Jump attacks，並提供變身專屬技能；該頁同時標記歷史／Neo覺醒後移除。",
    "Mage/Bellatrix.rep 的 SHA-256 綁定已核對來源；1124個取樣完整保留，"
    "從取樣127、tick1802出現 supergirl.img 變身主體；不把整段切成虛構的普通攻擊或跳躍動畫。",
)
NIU_EVIDENCE = (
    "https://wiki.dfo-world.com/index.php?title=Niu%27s_Combat_Technique&oldid=177319",
    "Niu's Combat Technique，公開頁1262／修訂177319／等級15，明示變更 Battle Mage 的 basic 與 dash attacks；不代表跑步姿勢變更。",
)
AVENGER_BODY = "sprite/character/priest/effect/avengerawakening/avenger.img"
MISTRESS_BODY = "sprite/character/priest/effect/atdemonization/temptressdisarming.img"
MISTRESS_WEAPON = "sprite/character/priest/effect/atdemonization/temptressweapon.img"
PROFILE_PREVIEW_PAGES = {
    "battle-mage-teana": 1282, "avenger-metamorphosis": 12631,
    "avenger-demonize": 9960, "mistress-transformation": 31181,
}


def profile_for_job(job_id):
    return next((profile for profile in PROFILE_FACTS if profile["job_id"] == job_id), None)


def profile_evidence(profile):
    return tuple(f"{source['title']} · page{source['page_id']} · rev{source['revision']} · {source['permalink']}"
                 for source in profile["sources"])


def profile_detail(profile):
    return (profile["conclusion"] + "\n分類：" + profile["classification"]
        + "；可信範圍：已核對的公開描述，並非原生動畫／按鍵序列映射。"
        + "\n普通攻擊播放依本次要求延後；目前只列狀態與入口，不以相關技能錄製冒充普通攻擊。\n"
        + "\n".join(profile_evidence(profile)))


def basic_change_evidence(job_id: str, kind: str) -> tuple[str, ...]:
    if job_id == "public:Female Mage|Battle Mage" and kind == "attack":
        return NIU_EVIDENCE
    if job_id == TEANA_JOB_ID and kind in ("attack", "jump"):
        return (TEANA_SOURCE_URL, *TEANA_EVIDENCE)
    if kind == "attack":
        profile = profile_for_job(job_id)
        if profile and profile["body_animation_change_supported"]:
            return profile_evidence(profile)
        permanent = next((item for item in PROFILE_FACTS if item["fact_id"] in
            ("ghostblade-basic", "spectre-professional") and
            job_id == "public:" + item["character"] + "|" + item["parent"]), None)
        if permanent:
            return profile_evidence(permanent)
    return ()


def teana_skill():
    """Supplement from an independently attributed page, not installed JSON."""
    from .public_catalog import PublicSkill
    return PublicSkill("public-skill:1282", 1282, "Teana Transformation", "Active / Awakening", True,
        TEANA_SOURCE_URL, 177025, "2024-05-14T05:21:27Z", "supplement:job_variants.py:Teana",
        ({"base": "Female Mage", "name": "Battle Mage", "family": "mage"},),
        required_level=50, level_text="50", categories=("Awakening", "Historical transformation"))


def replay_profile(character_id: str, relative_path: str, digest: str) -> dict:
    if (character_id == "public:Female Mage" and relative_path.casefold() == "mage/bellatrix.rep"
            and digest == BELLATRIX_SHA256):
        return {"body_path": TEANA_BODY, "initial_sample_index": 127,
                "evidence": TEANA_EVIDENCE, "outfit_disabled": "Teana 主體為獨立變身圖表，尚無可核對的 avatar 換裝映射；保留錄製外觀。"}
    if (character_id == "public:Male Priest" and relative_path.casefold() == "priest/awakening.rep"
            and digest == "1115d0f28eb309cad3329c783c16dcfd0a7ae3e501592981d587e53a02571fd0"):
        return {"render_roles": {AVENGER_BODY: "body"}, "initial_sample_index": 79,
            "profile_id": "Avenger-Demonize-exact-sha256-v061",
            "evidence": ("Demonize頁9960／修訂154887與實際avenger完整角色圖表已核對；保留556取樣，從79顯示變身主體。",),
            "outfit_disabled": "Demonize為獨立變身身體；尚無可核對的avatar衣裝替換對照。"}
    if (character_id == "public:Male Priest" and relative_path.casefold() == "priest/metamorphosis.rep"
            and digest == "61062f3bccdbb093490e805aaa7ac9b246ce9f26040bb0561eae4ff10fb021ba"):
        return {"initial_sample_index": 19, "profile_id": "Avenger-Metamorphosis-exact-sha256-v061",
            "evidence": ("Metamorphosis頁12631／修訂154899；保留742取樣，原身體及來源黑色調制保持不變，redeye只是眼部小圖，未改稱身體。",),
            "outfit_disabled": "半魔化保留原身體、色彩調制與眼部裝飾；尚無此狀態的已核對換裝對照。"}
    if (character_id == "public:Female Priest" and relative_path.casefold() == "atpriest/depravitysevensins.rep"
            and digest == "3ddd71cf87a0611bed9d201d450b7f83c1b8871873f471f3a73acb21b87f273a"):
        return {"render_roles": {MISTRESS_BODY: "body", MISTRESS_WEAPON: "clothes"}, "initial_sample_index": 80,
            "profile_id": "Mistress-Corruption-exact-sha256-v061",
            "evidence": ("Seven Sins of Corruption頁31181／修訂172694與實際temptress主體及配套武器圖表已核對；保留313取樣，從80顯示變身主體。",),
            "outfit_disabled": "此變身為獨立主體與配套武器；尚無可核對的avatar衣裝替換對照。"}
    return {}
