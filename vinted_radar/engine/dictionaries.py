"""Словари для отсева фейков и пометки дефектов (de/en/fr/it/es/pl/nl)."""

FAKE_TERMS = [
    "fake", "replica", "replika", "rep", "reps", "1 1", "unauthorized authentic",
    "dupe", "inspired", "kopie", "nachgemacht", "imitat", "nicht original", "no original",
    "not original", "non original", "pas original", "contrefacon", "copie", "copia",
    "imitacion", "imitazione", "podrobka", "falsyfikat", "nep", "namaak", "aaa quality",
]

DAMAGE_TERMS = [
    "defekt", "defekte", "kaputt", "loch", "locher", "fleck", "flecken", "riss", "risse",
    "beschadigt", "beschaedigt", "gebrochen", "verfarbt", "pilling",
    "damaged", "broken", "hole", "holes", "stain", "stains", "stained", "ripped", "torn",
    "faded", "abime", "abimee", "trou", "trous", "tache", "taches", "dechire",
    "rotto", "rotta", "buco", "buchi", "macchia", "macchie", "roto", "agujero", "mancha",
    "dziura", "plama", "uszkodzony", "uszkodzona", "kapot", "vlek", "vlekken", "scheur",
    "scheuren", "gescheurd", "beschadigd",
]
