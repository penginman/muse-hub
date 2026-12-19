"""Regression tests for the .role.md import/export contract."""

import uuid

import pytest


def _markdown(key: str, label: str = "代码评审官") -> str:
    return (
        "---\n"
        "schema: muse.role/v1\n"
        f"key: {key}\n"
        f"label: {label}\n"
        "role: worker\n"
        "default_name: Reviewer\n"
        "tagline: 专注发现回归问题\n"
        "tags: [review, code]\n"
        "accent: '#123456'\n"
        "---\n\n"
        "你负责审查改动并给出可复现的结论。\n"
    )


def test_role_md_import_creates_preset(client, admin_headers):
    key = f"role-md-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/role-presets/import",
        headers=admin_headers,
        json={"markdown": _markdown(key)},
    )
    assert response.status_code == 201, response.text
    preset = response.json()["data"]
    assert preset["key"] == key
    assert preset["label"] == "代码评审官"
    assert preset["tags"] == ["review", "code"]
    assert preset["prompt"] == "你负责审查改动并给出可复现的结论。"


def test_role_md_export_returns_roundtrip_markdown(client, admin_headers):
    created = client.post(
        "/api/role-presets",
        headers=admin_headers,
        json={
            "key": f"role-md-{uuid.uuid4().hex[:8]}",
            "label": "发布检查官",
            "role": "worker",
            "default_name": "Release",
            "tagline": "只放行可验证的改动",
            "tags": ["release", "check"],
            "accent": "#654321",
            "prompt": "逐步核对发布清单。",
        },
    )
    assert created.status_code == 201, created.text
    preset = created.json()["data"]
    exported = client.get(f"/api/role-presets/{preset['id']}/export", headers=admin_headers)
    assert exported.status_code == 200, exported.text
    data = exported.json()["data"]
    assert data["schema"] == "muse.role/v1"
    assert data["filename"] == f"{preset['key']}.role.md"
    assert data["content"].startswith("---\n")
    assert data["content"].endswith("逐步核对发布清单。\n")
    assert "schema: muse.role/v1" in data["content"]

    client.delete(f"/api/role-presets/{preset['id']}", headers=admin_headers)
    imported = client.post(
        "/api/role-presets/import", headers=admin_headers, json={"markdown": data["content"]}
    )
    assert imported.status_code == 201, imported.text
    restored = imported.json()["data"]
    assert restored["key"] == preset["key"]
    assert restored["tags"] == ["release", "check"]
    assert restored["prompt"] == "逐步核对发布清单。"


@pytest.mark.parametrize(
    ("markdown", "detail"),
    [
        ("not markdown", "frontmatter"),
        ("---\nschema: wrong/v1\nkey: a\nlabel: A\n---\n\nbody", "muse.role/v1"),
        ("---\nschema: muse.role/v1\nkey: a\nlabel: A\n---\n\n", "正文"),
        ("---\nschema: muse.role/v1\nkey: a\nlabel: A\n---\n\nbody", None),
    ],
)
def test_role_md_import_rejects_bad_markdown(client, admin_headers, markdown, detail):
    response = client.post(
        "/api/role-presets/import", headers=admin_headers, json={"markdown": markdown}
    )
    if detail is None:
        assert response.status_code == 201, response.text
    else:
        assert response.status_code == 400
        assert detail.lower() in response.json()["detail"].lower()


def test_role_md_import_duplicate_key_returns_409(client, admin_headers):
    key = f"role-md-{uuid.uuid4().hex[:8]}"
    payload = {"markdown": _markdown(key)}
    assert client.post("/api/role-presets/import", headers=admin_headers, json=payload).status_code == 201
    duplicate = client.post("/api/role-presets/import", headers=admin_headers, json=payload)
    assert duplicate.status_code == 409


def test_role_md_endpoints_require_admin(client):
    assert client.post("/api/role-presets/import", json={"markdown": "x"}).status_code == 401
    assert client.get("/api/role-presets/1/export").status_code == 401
