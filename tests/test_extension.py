"""Расширение Chrome: манифест, разбор подписей в JS (если есть node), выдача архива."""
import json
import os
import shutil
import subprocess

import pytest

EXT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extension")


def test_manifest_is_valid_mv3():
    with open(os.path.join(EXT, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    assert m["manifest_version"] == 3
    assert "https://www.vinted.de/*" in m["content_scripts"][0]["matches"]
    assert m["content_scripts"][0]["js"] == ["shared.js", "content.js"]
    for size, rel in m["icons"].items():
        assert os.path.isfile(os.path.join(EXT, rel)), rel
    for rel in ("background.js", "popup.html", "options.html", "popup.js", "options.js", "ui.css"):
        assert os.path.isfile(os.path.join(EXT, rel)), rel
    # к Vinted расширение само не ходит: постоянных host_permissions нет
    assert not m.get("host_permissions")


@pytest.mark.skipif(not shutil.which("node"), reason="node не установлен")
def test_js_label_parser_matches_python():
    from vinted_radar.vinted.catalog_html import parse_label
    labels = ["Nike Running Jacket, brand: Nike, condition: Good, size: M, 7.00 €, 8.05 €",
              "Gürtel, schwarz, Marke: Hugo Boss, Zustand: Neu mit Etikett, 12,50 €, 14,00 €",
              "Sweat, taille S, marque: Nike, état: Très bon état, taille: S, 13,00 €, 14,35 €",
              "Mantel, brand: Carhartt WIP, condition: Very good, 1.234,56 €, 1.297,00 €",
              "Just a title without anything"]
    script = ("const VR=require(%s);const L=%s;console.log(JSON.stringify(L.map(VR.parseLabel)))"
              % (json.dumps(os.path.join(EXT, "shared.js")), json.dumps(labels)))
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                    check=True).stdout)
    for label, js in zip(labels, out):
        py = parse_label(label)
        for k in ("title", "brand", "condition", "size", "price"):
            assert js[k] == py[k], (label, k, js[k], py[k])
        assert js["total"] == py["total"]
