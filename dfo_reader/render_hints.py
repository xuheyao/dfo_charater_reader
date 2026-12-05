"""Reviewed display-only composition hints; original roles/RGBA stay intact."""
from hashlib import sha256
from io import BytesIO
from .render_haptism import HAPTISM_GUARDS, HAPTISM_RECORDING_SHA256

INFIGHTER_GLOW_ENTRY = "sprite/character/priest/equipment/growtype/infighter.img"
INFIGHTER_GLOW_GUARDS = {
    4: ((61, 36), "0d6002264c19d61bd812d8344a5c166fbd89878e4ad4eecad2b4aec41dce7e9a"),
    5: ((65, 41), "10975a5250cee2f7d47868f6cd8a3fbc5d1997c2d2257708990e4a79c8455ccb"),
    6: ((64, 41), "8d6416bbd0b17b4ddd5b2ea5a4ddcadf3e705c40c1eb8622072d241a6ad57bf4"),
    7: ((64, 41), "8d6416bbd0b17b4ddd5b2ea5a4ddcadf3e705c40c1eb8622072d241a6ad57bf4"),
    164: ((36, 42), "0d44cd38e2ed48d489e34f554db8fe95df68777066858648559d9c07227ba845"),
    165: ((37, 42), "e4357162bc3c10f96f2e9ed49c009f7e9be56f7627aa9764380ad21ae5b82744"),
    166: ((40, 41), "3092f586d9669ad090b7e286b199d6987092ec5df9d09a9924b3287a685ec84b"),
    167: ((39, 40), "ec2b180cd64b1f15a371570b40c6bc33b33831e933e2326a1accd74698407f9f"),
    168: ((39, 40), "b0bb763c73765f69eec635f09352e41aed033931faa52163fe846701fa42429f"),
}
WILLDRIVER_QUARTER_GUARDS = {
    "sprite/character/priest/effect/willdriver/floor_c.img": ((400, 117), (-399.0, -116.0), "3bb9ee37148139df5a7267c2b0f2ac433a9989959fe3b48a5f58a4af2caf1851"),
    "sprite/character/priest/effect/willdriver/floor_d.img": ((404, 118), (-403.0, -117.0), "c624113133a934eb0fc9d5d04265d090a97c3971bab2a6291bc0dcc0586b0b4b"),
    "sprite/character/priest/effect/willdriver/floor_e.img": ((402, 118), (-401.0, -117.0), "2ea37ca2281af5c428543b570fa0450e4a845af539f0bbd5328d0d46023a036b"),
}


def _rgba(pixels):
    if isinstance(pixels, (bytes, bytearray, memoryview)):
        from PIL import Image
        with Image.open(BytesIO(pixels)) as source:
            return source.convert("RGBA")
    return pixels.convert("RGBA")


def reviewed_preview_composition(entry_name, image_index, pixels):
    if str(entry_name).replace("\\", "/").casefold() != INFIGHTER_GLOW_ENTRY or image_index not in INFIGHTER_GLOW_GUARDS:
        return ""
    image = _rgba(pixels)
    size, digest = INFIGHTER_GLOW_GUARDS[image_index]
    return "glow" if image.size == size and sha256(image.tobytes()).hexdigest() == digest else ""


def reviewed_preview_geometry(entry_name, image_index, pixels, *, raw_mode, rotation, origin, offset,
                              recording="", recording_sha256=""):
    normalized = str(entry_name).replace("\\", "/").casefold()
    haptism = HAPTISM_GUARDS.get((normalized, image_index))
    if haptism:
        if (str(recording).replace("\\", "/").casefold() != "priest/haptism.rep" or
                recording_sha256 != HAPTISM_RECORDING_SHA256 or rotation != 0 or raw_mode != haptism["mode"] or
                (tuple(origin), tuple(offset)) not in haptism["conditions"]):
            return ""
        image = _rgba(pixels)
        return haptism["geometry"] if image.size == haptism["size"] and sha256(image.tobytes()).hexdigest() == haptism["digest"] else ""
    guard = WILLDRIVER_QUARTER_GUARDS.get(normalized)
    if not guard or image_index != 0 or raw_mode != 3 or rotation != 0 or tuple(origin) != (468.0, 351.0):
        return ""
    size, expected_offset, digest = guard
    if tuple(offset) != expected_offset:
        return ""
    image = _rgba(pixels)
    return "quadrants_xy" if image.size == size and sha256(image.tobytes()).hexdigest() == digest else ""
