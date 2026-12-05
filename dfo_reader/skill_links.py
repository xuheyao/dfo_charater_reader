"""Reviewed exceptional links; never guess a skill from a similar filename.

The digest binds each exception to the exact independently inspected client
recording. Different data remains unlinked until its actual draws are reviewed.
"""

REVIEWED_REPLAY_LINKS = {
    ("Male Priest", 12631): {
        "filename": "Metamorphosis.rep",
        "sha256": "61062f3bccdbb093490e805aaa7ac9b246ce9f26040bb0561eae4ff10fb021ba",
        "evidence": "Metamorphosis頁12631／rev154899與742完整錄製取樣已核對，保留原pr_body0011及色彩調制，redeye僅為眼部小圖，未挪用惡魔殘影為主體。精確摘要限定。",
    },
    ("Male Priest", 9960): {
        "filename": "Awakening.rep",
        "sha256": "1115d0f28eb309cad3329c783c16dcfd0a7ae3e501592981d587e53a02571fd0",
        "evidence": "Demonize頁9960／rev154887：556完整錄製取樣，從79出現已視覺核對的avengerawakening/avenger.img完整惡魔主體；精確摘要限定，不依Awakening泛稱猜測其他檔案。",
    },
    ("Female Priest", 31181): {
        "filename": "DepravitySevenSins.rep",
        "sha256": "3ddd71cf87a0611bed9d201d450b7f83c1b8871873f471f3a73acb21b87f273a",
        "evidence": "Seven Sins of Corruption頁31181／rev172694：313完整錄製取樣，從80實際引用已視覺核對的atdemonization/temptressdisarming主體與temptressweapon武器。Seven Deadly Sins31163是另一個增益技能，沒有互相冒稱。",
    },
    ("Female Mage", 1282): {
        "filename": "Bellatrix.rep",
        "sha256": "eb2324523499c9f5fa4b4b7adbfa0eb3f2c68e294ab7bf45763415a2e5e1d33e",
        "evidence": (
            "已核對的歷史第一覺醒 Teana Transformation（頁1282／修訂177025）→ Mage/Bellatrix.rep；"
            "1124個完整取樣，從127/tick1802實際引用 bellatrix/supergirl.img 變身主體，"
            "與 supergirl_glow 分開保留。以實際錄製及獨立公開變身說明建立入口；不是原生PVF調用證明。"
            "SHA-256必須吻合。"
        ),
    },
    ("Male Gunner", 1190): {
        "filename": "Desperado.rep",
        "sha256": "631b3566cd2b22aa78b0a8f32c92b4e0e7a0182e05660e40297d6c84f8cb0864",
        "evidence": (
            "已核對的例外對應：男漫遊 Scud Genocide（公開頁 1190）→ Gunner/Desperado.rep；"
            "1039 個完整錄製樣本實際 draw 引用 /character/gunner/effect/scudgenocide/ 的 18 份 IMG，"
            "並核對平射移動／空中射擊姿勢。SHA-256 已吻合。"
            "舊人工註解 legacy:男枪手.txt 第27行及2020.3.20索引第882行亦保留 Desperado 的覺醒註記。"
        ),
    },
}
