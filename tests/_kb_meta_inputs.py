"""Literal copies of the `conformance/meta/rebuild/` vectors' inputs (#2569).

The tests of Pyrite's surfaces read these, so they collect, and fail on
behaviour, against a tree without the change (verify-red counts files outside
``tests/`` as the change). ``tests/test_meta_ledger.py`` checks that each copy
equals its vector, so the two cannot drift apart.
"""

INPUTS = {
    "source-attaches-by-url-and-hash": {
        "entry": "---\nid: river-survey\ntype: source_note\ntitle: River survey\nstatus: draft\nsources:\n  - url: https://example.org/report\n    title: Field report\n    quote: The river rose.\n  - url: https://example.org/report\n    title: Field report\n    quote: The gauge read 7.\n  - title: Notebook\nclaims:\n  - id: c1\n    assertion: The gauge read 7.\n    value: 7\n  - id: c2\n    assertion: The bank held.\n---\nThe river rose.\n",
        "declared": ["sources[].verified", "sources[].verified_date", "claims[].outcome"],
        "ledger": '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"checker","kind":"verification","target":"field:sources","note":"","source_ref":"https://example.org/report","value_hash":"sha256:fc6781d571bd2b080175b5af2ce3199b0b44824e061e513f48f0a297f74b574f","data":{"source_key":"sources","source_index":0,"verified":true,"verified_date":"2026-02-01"}}\n',
        "both": [],
    },
    "stale-claim-value-edited": {
        "entry": "---\nid: river-survey\ntype: source_note\ntitle: River survey\nstatus: draft\nsources:\n  - url: https://example.org/report\n    title: Field report\n    quote: The river rose.\n  - url: https://example.org/report\n    title: Field report\n    quote: The gauge read 7.\n  - title: Notebook\nclaims:\n  - id: c1\n    assertion: The gauge read 7.\n    value: 7\n  - id: c2\n    assertion: The bank held.\n---\nThe river rose.\n",
        "declared": ["sources[].verified", "sources[].verified_date", "claims[].outcome"],
        "ledger": '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"checker","kind":"verification","target":"field:claims","note":"","value_hash":"sha256:29bb1c2620b6057aa10f4bc826316313d99cade4c04cb4cf2d079901d37fb5c3","data":{"source_key":"claims","item_id":"c1","outcome":"supported"}}\n',
        "both": [],
    },
    "orphaned-key": {
        "entry": "---\nid: river-survey\ntype: source_note\ntitle: River survey\nstatus: draft\nsources:\n  - url: https://example.org/report\n    title: Field report\n    quote: The river rose.\n  - url: https://example.org/report\n    title: Field report\n    quote: The gauge read 7.\n  - title: Notebook\nclaims:\n  - id: c1\n    assertion: The gauge read 7.\n    value: 7\n  - id: c2\n    assertion: The bank held.\n---\nThe river rose.\n",
        "declared": ["sources[].verified", "sources[].verified_date", "claims[].outcome"],
        "ledger": '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"checker","kind":"verification","target":"field:claims","note":"","value_hash":"sha256:19b522b849cddde2d30615fb905bfb52293f9a36fb087b29bda3efcc399978f4","data":{"source_key":"claims","item_id":"c9","outcome":"supported"}}\n',
        "both": [],
    },
    "file-carries-the-sub-key": {
        "entry": "---\nid: river-survey\ntype: source_note\ntitle: River survey\nstatus: draft\nsources:\n  - url: https://example.org/report\n    title: Field report\n    quote: The river rose.\n    verified: true\n  - url: https://example.org/report\n    title: Field report\n    quote: The gauge read 7.\n  - title: Notebook\nclaims:\n  - id: c1\n    assertion: The gauge read 7.\n    value: 7\n  - id: c2\n    assertion: The bank held.\n---\nThe river rose.\n",
        "declared": ["sources[].verified", "sources[].verified_date", "claims[].outcome"],
        "ledger": '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"checker","kind":"verification","target":"field:sources","note":"","source_ref":"https://example.org/report","value_hash":"sha256:fc6781d571bd2b080175b5af2ce3199b0b44824e061e513f48f0a297f74b574f","data":{"source_key":"sources","source_index":0,"verified":false,"verified_date":"2026-02-02"}}\n',
        "both": ["sources[0].verified"],
    },
    "file-null-wins": {
        "entry": "---\nid: river-survey\ntype: source_note\ntitle: River survey\nstatus: draft\nsources:\n  - url: https://example.org/report\n    title: Field report\n    quote: The river rose.\n    verified: ~\n  - url: https://example.org/report\n    title: Field report\n    quote: The gauge read 7.\n    verified: null\n  - title: Notebook\nclaims:\n  - id: c1\n    assertion: The gauge read 7.\n    value: 7\n  - id: c2\n    assertion: The bank held.\n---\nThe river rose.\n",
        "declared": ["sources[].verified", "sources[].verified_date", "claims[].outcome"],
        "ledger": '{"id":"r-1","ts":"2026-02-01T09:00:00Z","author":"checker","kind":"verification","target":"field:sources","note":"","source_ref":"https://example.org/report","value_hash":"sha256:fc6781d571bd2b080175b5af2ce3199b0b44824e061e513f48f0a297f74b574f","data":{"source_key":"sources","source_index":0,"verified":false,"verified_date":"2026-02-02"}}\n',
        "both": ["sources[0].verified"],
    },
}
