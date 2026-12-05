"""Verified native icon pins and metadata for attributed Wiki fallback requests.

Entries pin original RGBA canvases; their declared reference method is native-format equality or visual review, not native skill-tree positions,
playability or animation/timing. Unknown references are intentionally absent.
The service must verify the current source pixels against this metadata.
Wiki references are resolved separately by wiki_icons, never promoted to native
pins merely because their named public page provides an icon.
"""
from typing import TypedDict


def wiki_icon_ref(title: str, page_url: str = ""):
    """Describe a lazy Wiki request without performing I/O on the UI thread."""
    from .contracts import SkillIconRef
    from .wiki_icons import skill_page_url
    try:
        url = skill_page_url(title, page_url)
    except ValueError:
        return None
    return SkillIconRef("", "", -1, "", "wiki_reference_icon", (url,),
        ("DFO Wiki 命名技能頁面參考；圖示按需讀取並快取，不代表已核對原生 IMG 索引。",))


class IconReference(TypedDict):
    archive_id: str
    entry_name: str
    image_index: int
    pixel_sha256: str
    size: tuple[int, int]
    reference_url: str
    reference_sha1: str
    match_indices: tuple[int, ...]
    evidence: str


ICON_REFERENCES: dict[tuple[str, int], IconReference] = {('Agent', 34032): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 36,
                    'pixel_sha256': 'fff0c3adb60e992f079a9c392ded8fc3cf21478038150073c4f2ca7bc97c40f4',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/b/b2/Annihilation.png',
                    'reference_sha1': 'd42e4b96e06a1e08ce050f6e993b5a0b4869dfb3',
                    'match_indices': (36,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (2005 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same left-origin large firing '
                                'flare with trailing rays.'},
 ('Agent', 34034): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 140,
                    'pixel_sha256': 'd6c8cfb03a5f823dbc658772d88ce8747f088aa4fd1cf33d5222258664c5e0a2',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/7/79/Coolheadedness.png',
                    'reference_sha1': '60c9ec4a85fba1b67487ba3434145681f9690a0b',
                    'match_indices': (140,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (2147 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same green asymmetric burst.'},
 ('Agent', 34038): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 142,
                    'pixel_sha256': '03125f29ae01593c34c50f210d3b3b3d32e8962d0a785717c735c44e95580c83',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/f/ff/Determination.png',
                    'reference_sha1': '1fe6dcc9dce1600fd0341ac51b760b8a469f7f26',
                    'match_indices': (142,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (2052 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same green raised fist outline.'},
 ('Agent', 34044): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 24,
                    'pixel_sha256': '69c62176694a1fdd9c59e329ff43e31e7431f6f2932f5a7aaf91d2bc211e8cdb',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/2/23/Assassination_Target.png',
                    'reference_sha1': '02d09962f6f37e91c272cef0dad10969a5587c84',
                    'match_indices': (24,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (1978 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same TARGET lettering in '
                                'circular sight.'},
 ('Agent', 34045): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 12,
                    'pixel_sha256': '8ab772f7e8159dc2254552884d011e72c6988643c8ce47568e5533972b7b1421',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/7/75/Consecutive_Shots.png',
                    'reference_sha1': 'c5e320ec94c98ca44f96c1801d86b37e7e7d8415',
                    'match_indices': (12,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (2000 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same paired impact flashes.'},
 ('Agent', 34049): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 20,
                    'pixel_sha256': 'cbdda8e3a1e614bdfe55b1347ccabe65e8ec59d32b54e8db21eedcd35ab63e00',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/8/86/Aimed_Shot.png',
                    'reference_sha1': '2d0380a3dac9f6b9f07eb0b0ea71a098c9e8b33a',
                    'match_indices': (20,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (1776 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same boxed crosshair and center '
                                'cross.'},
 ('Agent', 34053): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 30,
                    'pixel_sha256': 'f5b0a67080b0d09c44c2e1a75577c72f920554e1312b675c6b135a1559408d21',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/4/4a/Blade_Falcon.png',
                    'reference_sha1': '19a4247a6c9c925f6289c8b6d27bb86d449e5a75',
                    'match_indices': (30,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                'Raw/reference-encoded pixels are not identical (1953 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same circular blade loops.'},
 ('Agent', 34089): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 156,
                    'pixel_sha256': '3ee00f3613e37dfb9a5314fc58058673970caa625a5297882c13690af6080e7a',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/0/0b/Beam_Slash.png',
                    'reference_sha1': '8c14f452a66db1bb85389cb99ee6e29d2b447a6a',
                    'match_indices': (156,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (2094 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same curved yellow blade arc.'},
 ('Agent', 34090): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 160,
                    'pixel_sha256': '9c455b5305ed26aba539e1aaebe942bae33f824616ed34f7c35f22117e6574b7',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/d/dc/Core_Shield.png',
                    'reference_sha1': '9542b289d5b965205647747a1b3d5f730cd7d50e',
                    'match_indices': (160,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (2091 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same central shield glow and '
                                'horizontal circuit lines.'},
 ('Agent', 34091): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 144,
                    'pixel_sha256': 'ab3ea481509bbe044fa143d29a4728fcc24a8e509b79c21b30c9084c5083c25f',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/a/ab/Angle_Shot.png',
                    'reference_sha1': 'bfa8dcfc350529f26254076174dfe6a4d7041c6b',
                    'match_indices': (144,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '509f3f07bd38368bddb0233dcb8c7c81f6ca9c9440b3549e1a9a2bb543a4427d. '
                                'Raw/reference-encoded pixels are not identical (2044 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified.'},
 ('Agent', 34092): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 8,
                    'pixel_sha256': '622e90ec5e9cb14eac32b27fadf3016267d6d3f81bbb9966d71c34aa89c6c7c7',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/9/92/Black_Crescent.png',
                    'reference_sha1': 'a7825dc63cf5854cc7c004cc6dc6db98daeebb3f',
                    'match_indices': (8,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (1995 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same nested golden crescent '
                                'arcs.'},
 ('Agent', 34093): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 148,
                    'pixel_sha256': '0421ae8168542873a044a71f6f73e94f279576997f79859d47cf2168c686100c',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/c/cb/Mighty_Strike.png',
                    'reference_sha1': '7f8b5d6f1f7ab44a9710c8801d8103b69129a2d4',
                    'match_indices': (148,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (2101 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same tall descending arc and '
                                'ground impact.'},
 ('Agent', 34094): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 152,
                    'pixel_sha256': 'ef34226207e315ebc85b9f39c71ac41dc4d284172a7952ab90c6ab5059ec57f0',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/f/f2/Dead_Lift.png',
                    'reference_sha1': 'ed34d2a7be767001f65ffb398a4e13fed9ed37ba',
                    'match_indices': (152,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (2084 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same two sweeping curved '
                                'slashes.'},
 ('Agent', 34096): {'archive_id': 'sprite_character_gunblader_effect.npk',
                    'entry_name': 'sprite/character/gunblader/effect/skillicon.img',
                    'image_index': 42,
                    'pixel_sha256': '5b664e729950dba9711b441729fa9474be3f96d59ec8354fd8dc4b12857bc1e9',
                    'size': (28, 28),
                    'reference_url': 'https://wiki.dfo.world/images/0/0b/G-Bomb.png',
                    'reference_sha1': '1e0d840edd7ef6f5573b03b0ddcaa000f314ae18',
                    'match_indices': (42,),
                    'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                'reference in private comparison SHA-256 '
                                '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                'Raw/reference-encoded pixels are not identical (1992 raw RGBA bytes differ). '
                                'This is an explicit visual artwork link, not pixel equality or automatic '
                                'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                'canvas SHA-256 and size. Native K-panel position, prerequisites, playback and '
                                'timing remain unverified. Individual review: same grenade silhouette with '
                                'radial burst.'},
 ('Archer', 49654): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 50,
                     'pixel_sha256': 'b1ff85bc683c40bfd3da796d95124a1f649516dac3a35c8687ff1fa9a7e487ee',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/c/cf/Gapseeker.png',
                     'reference_sha1': '17b4f168e407d9b68d3ee007fe0dfede0194b5bc',
                     'match_indices': (50,),
                     'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                 'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha high '
                                 '1 bit -> 0/255. The original Wiki RGBA differs; this is not an unencoded '
                                 'hash-equality claim. Native pixels remain unchanged and runtime pins their '
                                 'original raw RGBA SHA-256. Icon identity does not establish native K-panel '
                                 'position, prerequisites, playback or timing.'},
 ('Archer', 49659): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 51,
                     'pixel_sha256': 'ba4642ee9c8c7c3c962074e1ffc2e175919767cce67dcfbd1acf5057c545f83b',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/2/28/Robust_Swing.png',
                     'reference_sha1': 'b4a53e2e38950fe4102aadf99f750e6758a023b1',
                     'match_indices': (51,),
                     'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                 'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha high '
                                 '1 bit -> 0/255. The original Wiki RGBA differs; this is not an unencoded '
                                 'hash-equality claim. Native pixels remain unchanged and runtime pins their '
                                 'original raw RGBA SHA-256. Icon identity does not establish native K-panel '
                                 'position, prerequisites, playback or timing.'},
 ('Archer', 49660): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 52,
                     'pixel_sha256': 'fff63b91dedb0a48d768ce7111856cb4e720803affe7372798362948373f35a6',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/1/11/Rising_Moonsault.png',
                     'reference_sha1': 'c548862f9942e8af5969afb7bbaf4fff123a1cb8',
                     'match_indices': (52,),
                     'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                 'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha high '
                                 '1 bit -> 0/255. The original Wiki RGBA differs; this is not an unencoded '
                                 'hash-equality claim. Native pixels remain unchanged and runtime pins their '
                                 'original raw RGBA SHA-256. Icon identity does not establish native K-panel '
                                 'position, prerequisites, playback or timing.'},
 ('Archer', 51284): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 90,
                     'pixel_sha256': '36cd1768beb538a35336e6ca96703d040c30d813a616bbea5677ba16a25c84e3',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/c/cd/Enable_Arbalest.png',
                     'reference_sha1': 'd33c749ebab7e97312dbcfb3c0d335774c185036',
                     'match_indices': (90,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                 'Raw/reference-encoded pixels are not identical (2171 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified. Individual review: same green standing '
                                 'arbalest user silhouette.'},
 ('Archer', 51292): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 93,
                     'pixel_sha256': '49f70fe754bac29ed19ad99a95918250c3896d8eeac0aef8f6d4efde494f629d',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/0/09/Boost_Gear.png',
                     'reference_sha1': '05ac137068af368ffb756ea3212828d6761f85de',
                     'match_indices': (93,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                 'Raw/reference-encoded pixels are not identical (2050 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified. Individual review: same upright leg and '
                                 'right-side gear.'},
 ('Archer', 51294): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 94,
                     'pixel_sha256': '65a4b0be9026d92782328aae30a40755f2a8239e864c3da4c61e6b39872a6bcf',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/e/e1/Bomb_Shooter.png',
                     'reference_sha1': '804cd22e15b233b75bb445b243bcc993289f7399',
                     'match_indices': (94,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                 'Raw/reference-encoded pixels are not identical (2020 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified. Individual review: same horizontal projectile '
                                 'and right-side branching explosion.'},
 ('Archer', 51340): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 110,
                     'pixel_sha256': '63d07721e9c3c7c497d8f9d79abb84658428a04f48c173f5d08214c717f4ac79',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/6/68/Don%27t_Lose_Him%2C_Falke%21.png',
                     'reference_sha1': '0ff99047949a5aec7f9dcee4ffd6a99704849987',
                     'match_indices': (110,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                 'Raw/reference-encoded pixels are not identical (2115 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified. Individual review: same green sweeping '
                                 'arm/bird form.'},
 ('Archer', 51350): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 100,
                     'pixel_sha256': 'ba421c6916f232bf85fbe73cbe3d25ce0b25769ab5f052c7669628b0e64c8355',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/1/1e/Arbalest_Mastery.png',
                     'reference_sha1': '5a1c2eb62d6b51d0419a531dd27821b4b77c528d',
                     'match_indices': (100,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '27773004a5a0d27ce6caceccd0abbb103fd571464c3da2564a885474d4649342. '
                                 'Raw/reference-encoded pixels are not identical (2114 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified. Individual review: same green arbalest '
                                 'silhouette and horizontal bolt.'},
 ('Archer', 51362): {'archive_id': 'sprite_character_archer_effect.npk',
                     'entry_name': 'sprite/character/archer/effect/skillicon.img',
                     'image_index': 108,
                     'pixel_sha256': 'e78b14e6a137bac0cedea9aff25b67d6a17ee3b854576cd898c9f794fe46e6f7',
                     'size': (28, 28),
                     'reference_url': 'https://wiki.dfo.world/images/3/39/Bolt_Rain.png',
                     'reference_sha1': '7e59f13961e5094f057ee8db23e12b2568691a6f',
                     'match_indices': (108,),
                     'evidence': 'Parent /root visually reviewed the same named icon artwork against the Wiki '
                                 'reference in private comparison SHA-256 '
                                 '509f3f07bd38368bddb0233dcb8c7c81f6ca9c9440b3549e1a9a2bb543a4427d. '
                                 'Raw/reference-encoded pixels are not identical (2053 raw RGBA bytes differ). '
                                 'This is an explicit visual artwork link, not pixel equality or automatic '
                                 'nearest-score acceptance. Runtime pins the actual unmodified native RGBA '
                                 'canvas SHA-256 and size. Native K-panel position, prerequisites, playback '
                                 'and timing remain unverified.'},
 ('Female Fighter', 350): {'archive_id': 'sprite_character_fighter_effect.npk',
                           'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                           'image_index': 12,
                           'pixel_sha256': '6e78278f20170ab1f43700860347e4fa6e383067c82ffc7ef31c7fa74c87ec08',
                           'size': (28, 28),
                           'reference_url': 'https://wiki.dfo.world/images/7/75/Doppelganger.png',
                           'reference_sha1': 'bf70bbc547b8f9884b9fa9a2dda7888a8f038fb7',
                           'match_indices': (12,),
                           'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                       'Wiki reference in private comparison SHA-256 '
                                       '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                       'Raw/reference-encoded pixels are not identical (2048 raw RGBA bytes '
                                       'differ). This is an explicit visual artwork link, not pixel equality '
                                       'or automatic nearest-score acceptance. Runtime pins the actual '
                                       'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                       'position, prerequisites, playback and timing remain unverified. '
                                       'Individual review: same standing figure with two offset silhouettes.'},
 ('Female Fighter', 365): {'archive_id': 'sprite_character_fighter_effect.npk',
                           'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                           'image_index': 20,
                           'pixel_sha256': 'e6ffbf5ff342afe26ac5b864b11ad03ac19d3135511ef5b5a022dd4a3591d089',
                           'size': (28, 28),
                           'reference_url': 'https://wiki.dfo.world/images/4/4a/Crouch.png',
                           'reference_sha1': '23fcca99062cafbd297f94abf4639ace582397bc',
                           'match_indices': (20,),
                           'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                       'Wiki reference in private comparison SHA-256 '
                                       '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                       'Raw/reference-encoded pixels are not identical (901 raw RGBA bytes '
                                       'differ). This is an explicit visual artwork link, not pixel equality '
                                       'or automatic nearest-score acceptance. Runtime pins the actual '
                                       'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                       'position, prerequisites, playback and timing remain unverified. '
                                       'Individual review: same hunched figure and downward streaks.'},
 ('Female Fighter', 369): {'archive_id': 'sprite_character_fighter_effect.npk',
                           'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                           'image_index': 34,
                           'pixel_sha256': '4dbac5d0de896170d9cc428d2c9a00f11d33c0cbd171f6edb4bb0417189984e5',
                           'size': (28, 28),
                           'reference_url': 'https://wiki.dfo.world/images/5/5d/Air_Walk_%28Female%29.png',
                           'reference_sha1': '213fed9bbe0bd4cff0e3e9525a1c668c82b42b56',
                           'match_indices': (34,),
                           'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                       'Wiki reference in private comparison SHA-256 '
                                       '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                       'Raw/reference-encoded pixels are not identical (874 raw RGBA bytes '
                                       'differ). This is an explicit visual artwork link, not pixel equality '
                                       'or automatic nearest-score acceptance. Runtime pins the actual '
                                       'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                       'position, prerequisites, playback and timing remain unverified. '
                                       'Individual review: same gold airborne figure and curved step marks.'},
 ('Female Fighter', 1167): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 138,
                            'pixel_sha256': '5d41956b92c5477fed46d353391d7d4ea1de0211d7c2fd2b0be5c395f350df0d',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/2/2a/Air_Steiner.png',
                            'reference_sha1': '80867b58d953864ac56a2c8675d91afb1ec356ab',
                            'match_indices': (138,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (2134 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same boot silhouette and vertical background '
                                        'accents.'},
 ('Female Fighter', 1168): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 180,
                            'pixel_sha256': 'c604b95010c83b8750bd0fa7901c2c1414b9eb7280fd7f71dced661ffe4ca51a',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/7/71/Elbow_Shock.png',
                            'reference_sha1': '381ec6989c2769f0da068eabe82e1de92e002782',
                            'match_indices': (180,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (2101 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same two standing figures in an elbow/grab pose.'},
 ('Female Fighter', 1170): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 184,
                            'pixel_sha256': '4bd6749c6f5ec7f21effddf02242ce3d6b9165a8ca10f863d5fa2c09985321a4',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/b/bf/Cyclone_Suplex.png',
                            'reference_sha1': 'a90e90fd4bf2df6b7fc4c0f65054861cac7cd4c0',
                            'match_indices': (184,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (1985 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same spiral above a low sweeping impact.'},
 ('Female Fighter', 1173): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 136,
                            'pixel_sha256': 'b74901691902dbbbd126d5b4022b7c23d5f0126f860067019bddebc4abb5f49d',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/7/73/Giant_Twister.png',
                            'reference_sha1': '873643c0e070e0ae6aec2635a2dfec58affa2656',
                            'match_indices': (136,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (2133 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same orange spiral funnel.'},
 ('Female Fighter', 1931): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 108,
                            'pixel_sha256': '91f8ce6c94f334764f527e6761894bf2e40431c7b3dd6022349930f2aee695ce',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/d/d4/Fling_%28Female%29.png',
                            'reference_sha1': '9bfa6c2f12a3d4257b3bb64709df2060e9978eab',
                            'match_indices': (108,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (2140 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same throwing figure and large rightward arrow.'},
 ('Female Fighter', 6394): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 216,
                            'pixel_sha256': 'bf2444a40c03d7600f8607a1458779159ecd0d906ed890a204e1a05f03e1a6fb',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/0/0a/Cyclone_Attack.png',
                            'reference_sha1': '31318eec6c00d59920e467a0b69a8c2a92decfd9',
                            'match_indices': (216,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (9 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same overlapping curved attack rings.'},
 ('Female Fighter', 6395): {'archive_id': 'sprite_character_fighter_effect.npk',
                            'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                            'image_index': 218,
                            'pixel_sha256': 'd64dc8dc1fdbe87ffacf09a7a723689d97c7505cacfc553ba63f7d615d422a6c',
                            'size': (28, 28),
                            'reference_url': 'https://wiki.dfo.world/images/d/d4/Air_Clutch.png',
                            'reference_sha1': '237e1fb45c67a17d6af585115f27caecee76305c',
                            'match_indices': (218,),
                            'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                        'the Wiki reference in private comparison SHA-256 '
                                        'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                        'Raw/reference-encoded pixels are not identical (12 raw RGBA bytes '
                                        'differ). This is an explicit visual artwork link, not pixel equality '
                                        'or automatic nearest-score acceptance. Runtime pins the actual '
                                        'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                        'position, prerequisites, playback and timing remain unverified. '
                                        'Individual review: same boot silhouette with full radial background.'},
 ('Female Fighter', 12788): {'archive_id': 'sprite_character_fighter_effect.npk',
                             'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                             'image_index': 342,
                             'pixel_sha256': '480d2f2c4de649508545d7fac1f086d796b313d151e43c3f985736ff9f083a62',
                             'size': (28, 28),
                             'reference_url': 'https://wiki.dfo.world/images/d/dc/Chain_Grab.png',
                             'reference_sha1': '62ea20a882179dd125229c66fa93574c51b623ca',
                             'match_indices': (342,),
                             'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                         'the Wiki reference in private comparison SHA-256 '
                                         'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                         'Raw/reference-encoded pixels are not identical (1063 raw RGBA bytes '
                                         'differ). This is an explicit visual artwork link, not pixel equality '
                                         'or automatic nearest-score acceptance. Runtime pins the actual '
                                         'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                         'position, prerequisites, playback and timing remain unverified. '
                                         'Individual review: same paired green grasping hands.'},
 ('Female Fighter', 12789): {'archive_id': 'sprite_character_fighter_effect.npk',
                             'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                             'image_index': 344,
                             'pixel_sha256': 'd9d02c6277fd6dfcb54358b1e57071082b6c17c9d1fe2f9d28badb3b27d8e202',
                             'size': (28, 28),
                             'reference_url': 'https://wiki.dfo.world/images/9/97/Giant_Swing.png',
                             'reference_sha1': '3c8e02c36b8b8064700faae0a7d92d1b5e887c75',
                             'match_indices': (344,),
                             'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                         'the Wiki reference in private comparison SHA-256 '
                                         'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                         'Raw/reference-encoded pixels are not identical (879 raw RGBA bytes '
                                         'differ). This is an explicit visual artwork link, not pixel equality '
                                         'or automatic nearest-score acceptance. Runtime pins the actual '
                                         'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                         'position, prerequisites, playback and timing remain unverified. '
                                         'Individual review: same figure within broad horizontal rings.'},
 ('Female Fighter', 15470): {'archive_id': 'sprite_character_fighter_effect.npk',
                             'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                             'image_index': 100,
                             'pixel_sha256': 'c199d9f950ec097b546f6549a1e0db38e3ececa76b1130d8dd81843ce75fa1f5',
                             'size': (28, 28),
                             'reference_url': 'https://wiki.dfo.world/images/f/f5/Explosive_Hook.png',
                             'reference_sha1': 'd50cc9ae063e8276b68e3618bdc8b4099d1e91bd',
                             'match_indices': (100,),
                             'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                         'the Wiki reference in private comparison SHA-256 '
                                         '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                         'Raw/reference-encoded pixels are not identical (2185 raw RGBA bytes '
                                         'differ). This is an explicit visual artwork link, not pixel equality '
                                         'or automatic nearest-score acceptance. Runtime pins the actual '
                                         'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                         'position, prerequisites, playback and timing remain unverified. '
                                         'Individual review: same hanging round bomb and lit fuse.'},
 ('Female Fighter', 26914): {'archive_id': 'sprite_character_fighter_effect.npk',
                             'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                             'image_index': 356,
                             'pixel_sha256': 'b3aa36dcb26301a23011493b8eebe26e08d55cee98fc47e21d00daa64f041e5a',
                             'size': (28, 28),
                             'reference_url': 'https://wiki.dfo.world/images/c/c7/Chain_Connection.png',
                             'reference_sha1': '782eeb7a6ea6f629a8c769049c8fd4344d3712f5',
                             'match_indices': (356,),
                             'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                         'the Wiki reference in private comparison SHA-256 '
                                         'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                         'Raw/reference-encoded pixels are not identical (891 raw RGBA bytes '
                                         'differ). This is an explicit visual artwork link, not pixel equality '
                                         'or automatic nearest-score acceptance. Runtime pins the actual '
                                         'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                         'position, prerequisites, playback and timing remain unverified. '
                                         'Individual review: same central hand/contact form and radiating '
                                         'marks.'},
 ('Female Fighter', 43507): {'archive_id': 'sprite_character_fighter_effect.npk',
                             'entry_name': 'sprite/character/fighter/effect/skillicon.img',
                             'image_index': 394,
                             'pixel_sha256': '6e48dec236b4bf45817c886e383acdc565961f17310cfef0e37153c73bc26232',
                             'size': (28, 28),
                             'reference_url': 'https://wiki.dfo.world/images/b/b5/Joint_Smash.png',
                             'reference_sha1': '37bca1e64e9531637bf20ba69af0f95d7f63c4a7',
                             'match_indices': (394,),
                             'evidence': 'Parent /root visually reviewed the same named icon artwork against '
                                         'the Wiki reference in private comparison SHA-256 '
                                         '509f3f07bd38368bddb0233dcb8c7c81f6ca9c9440b3549e1a9a2bb543a4427d. '
                                         'Raw/reference-encoded pixels are not identical (1234 raw RGBA bytes '
                                         'differ). This is an explicit visual artwork link, not pixel equality '
                                         'or automatic nearest-score acceptance. Runtime pins the actual '
                                         'unmodified native RGBA canvas SHA-256 and size. Native K-panel '
                                         'position, prerequisites, playback and timing remain unverified.'},
 ('Female Mage', 97): {'archive_id': 'sprite_character_mage_effect.npk',
                       'entry_name': 'sprite/character/mage/effect/skillicon.img',
                       'image_index': 156,
                       'pixel_sha256': '2008aea867a117fe5bb6e8077a9e6ff6a52088eaa6bd7ca395afbb96515a6ed6',
                       'size': (28, 28),
                       'reference_url': 'https://wiki.dfo.world/images/d/d9/Aerial_Lantern_Firebomb.png',
                       'reference_sha1': 'ca99e88c42801f0499a69e02bd3e8908544f6fe1',
                       'match_indices': (156,),
                       'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                   'Wiki reference in private comparison SHA-256 '
                                   '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                   'Raw/reference-encoded pixels are not identical (2286 raw RGBA bytes '
                                   'differ). This is an explicit visual artwork link, not pixel equality or '
                                   'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                   'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                   'prerequisites, playback and timing remain unverified. Individual review: '
                                   'same green hollow fire projectile and upper-left flame trail.'},
 ('Female Mage', 108): {'archive_id': 'sprite_character_mage_effect.npk',
                        'entry_name': 'sprite/character/mage/effect/skillicon.img',
                        'image_index': 10,
                        'pixel_sha256': '09a0b8da89bd2325379550257fc1538de4a544516fae2f0f5f241cdc10215551',
                        'size': (28, 28),
                        'reference_url': 'https://wiki.dfo.world/images/e/ee/Dragon_Fang_%28Female_Mage%29.png',
                        'reference_sha1': '3d657fcdb6341668411bb57e574695c14e41e1d6',
                        'match_indices': (10,),
                        'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                    'Wiki reference in private comparison SHA-256 '
                                    '6b43af39490d55b1f48875e946a4a5b19f5b582ca4518b73871540b2f1193fd8. '
                                    'Raw/reference-encoded pixels are not identical (2331 raw RGBA bytes '
                                    'differ). This is an explicit visual artwork link, not pixel equality or '
                                    'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                    'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                    'prerequisites, playback and timing remain unverified. Individual review: '
                                    'same rightward spear/arrow and rounded leading edge.'},
 ('Female Mage', 113): {'archive_id': 'sprite_character_mage_effect.npk',
                        'entry_name': 'sprite/character/mage/effect/skillicon.img',
                        'image_index': 98,
                        'pixel_sha256': 'd04256a00e85960d306d45bca4205baff6b058516d4dc7555c2ef3964f65ac15',
                        'size': (28, 28),
                        'reference_url': 'https://wiki.dfo.world/images/b/b8/Disenchant.png',
                        'reference_sha1': '6fff805c2272c1717584565ec580518511eddeea',
                        'match_indices': (98,),
                        'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                    'Wiki reference in private comparison SHA-256 '
                                    '7a1ae2e3e461010193bdc53a4aa2205197172f94a137f04368511a5a003de1bc. '
                                    'Raw/reference-encoded pixels are not identical (2328 raw RGBA bytes '
                                    'differ). This is an explicit visual artwork link, not pixel equality or '
                                    'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                    'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                    'prerequisites, playback and timing remain unverified. Individual review: '
                                    'same upward-pointing burst above a curved lower form.'},
 ('Female Mage', 1261): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 194,
                         'pixel_sha256': 'baba516a382cfbf9f0e43d12915156f8828540597008d860852c03d63bb63431',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/8/89/Concentrated_Mana_Shield.png',
                         'reference_sha1': 'bb6177701c2a98a586fa403bd10496ee75f6a6a8',
                         'match_indices': (194,),
                         'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                     'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                     'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                     'unencoded hash-equality claim. Native pixels remain unchanged and '
                                     'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                     'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 1267): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 6,
                         'pixel_sha256': 'f1a9bc8c82751184378ba112aadeb280bfaf98455e92432892a0e37e5ffbb3f3',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/e/ea/Full_Swing.png',
                         'reference_sha1': 'aa92933e39974dfb240b703804b899a6899c620c',
                         'match_indices': (6,),
                         'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                     'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                     'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                     'unencoded hash-equality claim. Native pixels remain unchanged and '
                                     'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                     'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 1276): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 190,
                         'pixel_sha256': '807e7fa7dc27c89234834ab5a53474b0457643ac2e1667304592108a36dc8d5a',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/b/bc/Chaser_Press.png',
                         'reference_sha1': '522764c14756a68dee88e6f81b0a3ee8a78550f3',
                         'match_indices': (190,),
                         'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                     'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                     'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                     'unencoded hash-equality claim. Native pixels remain unchanged and '
                                     'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                     'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 1281): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 226,
                         'pixel_sha256': 'a61b843669c3f6474aed7e14962a32fc26eb624768b8b927140fc396a49b5b11',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/d/dd/Battle_Groove.png',
                         'reference_sha1': '04751c0fa2b475a6ba7ebab37714d90eb5dbe04d',
                         'match_indices': (226,),
                         'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                     'Wiki reference in private comparison SHA-256 '
                                     '7dab88c6ad5cb37073974e0f9e5c9083f52bd56dd9dcfbbfc3af39b34a75a2b1. '
                                     'Raw/reference-encoded pixels are not identical (2099 raw RGBA bytes '
                                     'differ). This is an explicit visual artwork link, not pixel equality or '
                                     'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                     'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                     'prerequisites, playback and timing remain unverified. Individual review: '
                                     'same green figure surrounded by rising spikes.'},
 ('Female Mage', 1282): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 220,
                         'pixel_sha256': '347766a0a3d9af94078b6496a223182d6bfe13e0353946e752fec37cba993c7e',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/3/3b/Teana_Transformation.png',
                         'reference_sha1': 'e84549d1c9d477dbfde5a3e271b0fb2161cd32e1',
                         'match_indices': (220,),
                         'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                     'Wiki reference in private comparison SHA-256 '
                                     '509f3f07bd38368bddb0233dcb8c7c81f6ca9c9440b3549e1a9a2bb543a4427d. '
                                     'Raw/reference-encoded pixels are not identical (1954 raw RGBA bytes '
                                     'differ). This is an explicit visual artwork link, not pixel equality or '
                                     'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                     'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                     'prerequisites, playback and timing remain unverified.'},
 ('Female Mage', 2879): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 150,
                         'pixel_sha256': '0c4e616440519857a5b43a84150fb5006a3e4859968f5c5ce0a2e0b24d7998f7',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/2/22/Chaser.png',
                         'reference_sha1': '51d3f1e92da4cb7caf653c3a34232093fee57ade',
                         'match_indices': (150,),
                         'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                     'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                     'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                     'unencoded hash-equality claim. Native pixels remain unchanged and '
                                     'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                     'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 8267): {'archive_id': 'sprite_character_mage_effect.npk',
                         'entry_name': 'sprite/character/mage/effect/skillicon.img',
                         'image_index': 342,
                         'pixel_sha256': 'a90536184cead0513790b3bfc16faf3b13eff2106d126fcb7dec49eb51e2c53d',
                         'size': (28, 28),
                         'reference_url': 'https://wiki.dfo.world/images/d/d5/Double_Swing.png',
                         'reference_sha1': '3e4562b52958abdd801836c81c6d16d57843f48c',
                         'match_indices': (342,),
                         'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                     'Wiki reference in private comparison SHA-256 '
                                     '7dab88c6ad5cb37073974e0f9e5c9083f52bd56dd9dcfbbfc3af39b34a75a2b1. '
                                     'Raw/reference-encoded pixels are not identical (16 raw RGBA bytes '
                                     'differ). This is an explicit visual artwork link, not pixel equality or '
                                     'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                     'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                     'prerequisites, playback and timing remain unverified. Individual review: '
                                     'same paired narrow arcing slashes.'},
 ('Female Mage', 12408): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 534,
                          'pixel_sha256': 'aea24f163f10f1a4c65fb7765292d892573b34b982a5ac1d2ee36a54dec9ede8',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/4/4a/Apostilize.png',
                          'reference_sha1': '01464a328fd95d4bda59b1ff44b03061cfd3aa37',
                          'match_indices': (534,),
                          'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                      'Wiki reference in private comparison SHA-256 '
                                      'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                      'Raw/reference-encoded pixels are not identical (1764 raw RGBA bytes '
                                      'differ). This is an explicit visual artwork link, not pixel equality or '
                                      'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                      'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                      'prerequisites, playback and timing remain unverified. Individual '
                                      'review: same gold figure within circular transformation arcs.'},
 ('Female Mage', 29356): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 570,
                          'pixel_sha256': '8b7ae47b92f5122e54b0b20fcdd707a9802e6a94417f1e93a0e2b8e879d8523b',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/f/f4/Apostle_Dance.png',
                          'reference_sha1': 'e5b361b0707f79b597a028fe87cce1b00da0a488',
                          'match_indices': (570,),
                          'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                      'Wiki reference in private comparison SHA-256 '
                                      'e52171e6e28af3dde4d020fa99c465100228321b28071027ab5fb1b9dcd419f2. '
                                      'Raw/reference-encoded pixels are not identical (2021 raw RGBA bytes '
                                      'differ). This is an explicit visual artwork link, not pixel equality or '
                                      'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                      'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                      'prerequisites, playback and timing remain unverified. Individual '
                                      'review: same broad diagonal yellow slash from lower left.'},
 ('Female Mage', 39912): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 636,
                          'pixel_sha256': 'd0d9c62fd276a96894071c0051aa2342c83097b7a2fa32ac80ff5b805a0f9827',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/4/48/Cancel_Transformation.png',
                          'reference_sha1': '15b9baf0e5d44bb68061e55706b95fa2b3be512f',
                          'match_indices': (636,),
                          'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                      'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                      'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                      'unencoded hash-equality claim. Native pixels remain unchanged and '
                                      'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                      'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 39929): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 662,
                          'pixel_sha256': '6b67767368cddeb6a1677ce5712795797d91978d440ba7b2d68c32029032a509',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/c/ca/Chaser_Cluster.png',
                          'reference_sha1': 'e7f9cec334086902935df342ede6b07609c12d25',
                          'match_indices': (662,),
                          'evidence': 'Exact same-size full RGBA byte equality after reference encoding to '
                                      'documented ARGB1555: RGB high 5 bits, decoded with (v<<3)|(v>>2); alpha '
                                      'high 1 bit -> 0/255. The original Wiki RGBA differs; this is not an '
                                      'unencoded hash-equality claim. Native pixels remain unchanged and '
                                      'runtime pins their original raw RGBA SHA-256. Icon identity does not '
                                      'establish native K-panel position, prerequisites, playback or timing.'},
 ('Female Mage', 44244): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 806,
                          'pixel_sha256': '2ceed941cca043160c28021028a935a8b385340bffb451bcbbaac4323c5cb89a',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/7/74/Armonia.png',
                          'reference_sha1': '65277aee059259bb11f9c839c2f49757679a9c53',
                          'match_indices': (806,),
                          'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                      'Wiki reference in private comparison SHA-256 '
                                      '7dab88c6ad5cb37073974e0f9e5c9083f52bd56dd9dcfbbfc3af39b34a75a2b1. '
                                      'Raw/reference-encoded pixels are not identical (2123 raw RGBA bytes '
                                      'differ). This is an explicit visual artwork link, not pixel equality or '
                                      'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                      'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                      'prerequisites, playback and timing remain unverified. Individual '
                                      'review: same green central star and diagonal streak.'},
 ('Female Mage', 44261): {'archive_id': 'sprite_character_mage_effect.npk',
                          'entry_name': 'sprite/character/mage/effect/skillicon.img',
                          'image_index': 812,
                          'pixel_sha256': '059678ab84dcc4e281cfa88dc409b1e88f542b45ccee26dee34f54d8b255506e',
                          'size': (28, 28),
                          'reference_url': 'https://wiki.dfo.world/images/c/ce/Dimension_Rend_-_Full_Swing.png',
                          'reference_sha1': '3ddf6e3853de54191bd0c1b75508bc1c80761175',
                          'match_indices': (812,),
                          'evidence': 'Parent /root visually reviewed the same named icon artwork against the '
                                      'Wiki reference in private comparison SHA-256 '
                                      '7dab88c6ad5cb37073974e0f9e5c9083f52bd56dd9dcfbbfc3af39b34a75a2b1. '
                                      'Raw/reference-encoded pixels are not identical (1909 raw RGBA bytes '
                                      'differ). This is an explicit visual artwork link, not pixel equality or '
                                      'automatic nearest-score acceptance. Runtime pins the actual unmodified '
                                      'native RGBA canvas SHA-256 and size. Native K-panel position, '
                                      'prerequisites, playback and timing remain unverified. Individual '
                                      'review: same large orange curved sweep and lower diagonal lines.'}}

# Reference verification class; the runtime guard still hashes unmodified native RGBA.
ICON_VERIFICATION_METHODS: dict[tuple[str, int], str] = {('Agent', 34032): 'visual_reviewed_native_icon',
 ('Agent', 34034): 'visual_reviewed_native_icon',
 ('Agent', 34038): 'visual_reviewed_native_icon',
 ('Agent', 34044): 'visual_reviewed_native_icon',
 ('Agent', 34045): 'visual_reviewed_native_icon',
 ('Agent', 34049): 'visual_reviewed_native_icon',
 ('Agent', 34053): 'visual_reviewed_native_icon',
 ('Agent', 34089): 'visual_reviewed_native_icon',
 ('Agent', 34090): 'visual_reviewed_native_icon',
 ('Agent', 34091): 'visual_reviewed_native_icon',
 ('Agent', 34092): 'visual_reviewed_native_icon',
 ('Agent', 34093): 'visual_reviewed_native_icon',
 ('Agent', 34094): 'visual_reviewed_native_icon',
 ('Agent', 34096): 'visual_reviewed_native_icon',
 ('Archer', 49654): 'native_format_exact_icon',
 ('Archer', 49659): 'native_format_exact_icon',
 ('Archer', 49660): 'native_format_exact_icon',
 ('Archer', 51284): 'visual_reviewed_native_icon',
 ('Archer', 51292): 'visual_reviewed_native_icon',
 ('Archer', 51294): 'visual_reviewed_native_icon',
 ('Archer', 51340): 'visual_reviewed_native_icon',
 ('Archer', 51350): 'visual_reviewed_native_icon',
 ('Archer', 51362): 'visual_reviewed_native_icon',
 ('Female Fighter', 350): 'visual_reviewed_native_icon',
 ('Female Fighter', 365): 'visual_reviewed_native_icon',
 ('Female Fighter', 369): 'visual_reviewed_native_icon',
 ('Female Fighter', 1167): 'visual_reviewed_native_icon',
 ('Female Fighter', 1168): 'visual_reviewed_native_icon',
 ('Female Fighter', 1170): 'visual_reviewed_native_icon',
 ('Female Fighter', 1173): 'visual_reviewed_native_icon',
 ('Female Fighter', 1931): 'visual_reviewed_native_icon',
 ('Female Fighter', 6394): 'visual_reviewed_native_icon',
 ('Female Fighter', 6395): 'visual_reviewed_native_icon',
 ('Female Fighter', 12788): 'visual_reviewed_native_icon',
 ('Female Fighter', 12789): 'visual_reviewed_native_icon',
 ('Female Fighter', 15470): 'visual_reviewed_native_icon',
 ('Female Fighter', 26914): 'visual_reviewed_native_icon',
 ('Female Fighter', 43507): 'visual_reviewed_native_icon',
 ('Female Mage', 97): 'visual_reviewed_native_icon',
 ('Female Mage', 108): 'visual_reviewed_native_icon',
 ('Female Mage', 113): 'visual_reviewed_native_icon',
 ('Female Mage', 1261): 'native_format_exact_icon',
 ('Female Mage', 1267): 'native_format_exact_icon',
 ('Female Mage', 1276): 'native_format_exact_icon',
 ('Female Mage', 1281): 'visual_reviewed_native_icon',
 ('Female Mage', 1282): 'visual_reviewed_native_icon',
 ('Female Mage', 2879): 'native_format_exact_icon',
 ('Female Mage', 8267): 'visual_reviewed_native_icon',
 ('Female Mage', 12408): 'visual_reviewed_native_icon',
 ('Female Mage', 29356): 'visual_reviewed_native_icon',
 ('Female Mage', 39912): 'native_format_exact_icon',
 ('Female Mage', 39929): 'native_format_exact_icon',
 ('Female Mage', 44244): 'visual_reviewed_native_icon',
 ('Female Mage', 44261): 'visual_reviewed_native_icon'}
