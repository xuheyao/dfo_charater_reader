"""Per-source visual pose templates, not recovered ANI choreography or timing.

Original rows were reviewed against individual body tables on 2026-12-01.
The Female Fighter row was corrected by the 2026-12-03 source review and is
also bound to its exact IMG payload digest. Archer airborne/crouch observations
are preview morphology, not a recovered full jump trajectory. A different
sheet never inherits these ranges. See research/v06-backend-notes.md and the
historical research/basic-demo-visual-review.md for evidence and limits.
"""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class BodyDemoSet:
    entry_basename: str
    frame_count: int
    idle: tuple[int, ...]
    walk: tuple[int, ...]
    run: tuple[int, ...]
    down: tuple[int, ...]
    jump: tuple[int, ...] = ()
    crouch: tuple[int, ...] = ()
    attack: tuple[int, ...] = ()
    entry_sha256: str = ""


# These are deliberately individual source observations. A neighbouring
# character's bounds are not used when a source table is missing or changes.
DEMOS = {
    "swordman": BodyDemoSet("sm_body0000.img", 179, (0, 1, 2), tuple(range(98, 106)), tuple(range(51, 59)), (47, 48, 49, 50)),
    "atswordman": BodyDemoSet("sg_body0000.img", 246, (0, 1, 2, 3, 4), tuple(range(13, 23)), tuple(range(151, 159)), (141, 142, 143)),
    "fighter": BodyDemoSet("ft_body0000.img", 136, (0, 1, 2, 3), tuple(range(9, 17)), tuple(range(17, 25)), tuple(range(27, 32)),
        jump=tuple(range(43, 47)), crouch=(32, 33), entry_sha256="d1138c0f3742ff9655abefdda1606caba30821137bb9ba645dea9f53579125b7"),
    "atfighter": BodyDemoSet("fm_body0000.img", 161, (0, 1, 2, 3), tuple(range(4, 12)), tuple(range(136, 144)), (76, 77, 78)),
    "gunner": BodyDemoSet("gn_body0000.img", 215, (0, 1, 2, 3), tuple(range(55, 63)), tuple(range(103, 111)), (125, 126, 127)),
    "atgunner": BodyDemoSet("gg_body0000.img", 143, (0, 1, 2, 3), tuple(range(68, 76)), tuple(range(76, 82)), (91,)),
    "mage": BodyDemoSet("mg_body0000.img", 174, (10, 11, 12, 13), tuple(range(0, 8)), (18, 19, 20, 21), (30, 31, 32, 33, 34)),
    "atmage": BodyDemoSet("mm_body0000.img", 181, (0, 1, 2, 3), tuple(range(20, 28)), tuple(range(28, 36)), (177, 178, 179)),
    "priest": BodyDemoSet("pr_body0000.img", 197, (0, 1, 2, 3), tuple(range(65, 73)), tuple(range(73, 79)), (124, 125, 126)),
    "atpriest": BodyDemoSet("pg_body0000.img", 181, (0, 1, 2, 3), tuple(range(13, 21)), tuple(range(21, 29)), (53, 54, 55)),
    "thief": BodyDemoSet("th_body0000.img", 176, (0, 1, 2, 3, 4), tuple(range(18, 26)), tuple(range(59, 67)), (93, 94, 95)),
    "knight": BodyDemoSet("kn_body0000.img", 201, (0, 1, 2, 3, 4, 5), tuple(range(12, 22)), tuple(range(22, 30)), (197, 198, 199)),
    "demoniclancer": BodyDemoSet("dl_body0000.img", 206, (0, 1, 2, 3), tuple(range(9, 17)), tuple(range(17, 25)), (177, 178, 179)),
    "gunblader": BodyDemoSet("gb_body0000.img", 184, (10, 11, 12, 13, 14), tuple(range(15, 23)), tuple(range(23, 31)), (147, 148, 149)),
    "archer": BodyDemoSet("ac_body0000.img", 252, (0, 1, 2, 3), tuple(range(4, 12)), tuple(range(12, 20)), (33, 34, 35),
        jump=tuple(range(25, 30)), crouch=(36,)),
}

DEMO_LABELS = {"idle": "站立／待機", "walk": "走路", "run": "跑步", "down": "倒地",
               "attack": "普通攻擊", "jump": "跳躍姿勢", "crouch": "下蹲姿勢"}
DEMO_NOTE = "逐角色核對原始切片後建立的預覽模板；未還原原生 ANI 次序、循環條件或原始姿勢時長。"

