"""Free labels on invoices: normalised, filterable, counted."""

import pytest

from invoice_api.models.invoice import INVOICE_MAX_TAGS, INVOICE_TAG_MAX_LENGTH

URL = "/api/invoices"


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a, "Acme S.L.")


async def test_tags_are_normalised_and_deduplicated(client, headers_a, supplier, make_invoice):
    created = await make_invoice(
        headers_a, supplier["id"], tags=["  Office ", "office", "TRAVEL  2026", "Travel 2026"]
    )

    assert created["tags"] == ["office", "travel 2026"]


async def test_an_invoice_has_no_tags_by_default(client, headers_a, supplier, make_invoice):
    assert (await make_invoice(headers_a, supplier["id"]))["tags"] == []


async def test_patch_replaces_the_tags_and_clearing_is_an_empty_list(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"], tags=["a", "b"])
    url = f"{URL}/{created['id']}"

    replaced = await client.patch(url, json={"tags": ["c"]}, headers=headers_a)
    cleared = await client.patch(url, json={"tags": []}, headers=headers_a)
    null = await client.patch(url, json={"tags": None}, headers=headers_a)

    assert replaced.json()["tags"] == ["c"]
    assert cleared.json()["tags"] == []
    assert null.status_code == 422
    history = (await client.get(f"{url}/history", headers=headers_a)).json()
    assert [(h["field"], h["old_value"], h["new_value"]) for h in history] == [
        ("tags", "a, b", "c"),
        ("tags", "c", None),
    ]


@pytest.mark.parametrize(
    "tags",
    [
        ["x" * (INVOICE_TAG_MAX_LENGTH + 1)],
        [""],
        ["   "],
        [f"t{i}" for i in range(INVOICE_MAX_TAGS + 1)],
        "office",
        [1],
    ],
)
async def test_invalid_tags_are_422(client, headers_a, supplier, tags):
    body = {
        "number": "T-1",
        "supplier_id": supplier["id"],
        "base_amount": "100.00",
        "tax_amount": "21.00",
        "total_amount": "121.00",
        "issue_date": "2026-03-15",
        "tags": tags,
    }
    assert (await client.post(URL, json=body, headers=headers_a)).status_code == 422


async def test_the_limits_are_accepted(client, headers_a, supplier, make_invoice):
    tags = ["x" * INVOICE_TAG_MAX_LENGTH] + [f"t{i}" for i in range(INVOICE_MAX_TAGS - 1)]

    created = await make_invoice(headers_a, supplier["id"], tags=tags)

    assert len(created["tags"]) == INVOICE_MAX_TAGS


async def test_filtering_by_tag_requires_all_the_tags_given(
    client, headers_a, supplier, make_invoice
):
    one = await make_invoice(headers_a, supplier["id"], number="1", tags=["office"])
    both = await make_invoice(headers_a, supplier["id"], number="2", tags=["office", "tax"])
    await make_invoice(headers_a, supplier["id"], number="3")

    def ids(response):
        return {i["id"] for i in response.json()}

    assert ids(await client.get(f"{URL}?tag=office", headers=headers_a)) == {
        one["id"],
        both["id"],
    }
    assert ids(await client.get(f"{URL}?tag=OFFICE&tag=tax", headers=headers_a)) == {
        both["id"]
    }
    assert ids(await client.get(f"{URL}?tag=nothing", headers=headers_a)) == set()
    csv = (await client.get(f"{URL}/export.csv?tag=tax", headers=headers_a)).text
    assert "office tax" in csv
    assert len(csv.strip().splitlines()) == 2  # the header and one invoice


async def test_the_tag_list_counts_only_the_users_own(
    client, headers_a, headers_b, supplier, make_invoice, make_supplier
):
    await make_invoice(headers_a, supplier["id"], number="1", tags=["office", "tax"])
    await make_invoice(headers_a, supplier["id"], number="2", tags=["office"])
    other = await make_supplier(headers_b, "Other")
    await make_invoice(headers_b, other["id"], number="1", tags=["secret"])

    mine = await client.get(f"{URL}/tags", headers=headers_a)

    assert mine.json() == [{"tag": "office", "count": 2}, {"tag": "tax", "count": 1}]
    assert (await client.get(f"{URL}/tags", headers=headers_b)).json() == [
        {"tag": "secret", "count": 1}
    ]
    assert (await client.get(f"{URL}/tags")).status_code == 401


async def test_tags_survive_the_trash(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"], tags=["keep"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    (item,) = (await client.get(f"{URL}/trash", headers=headers_a)).json()

    restored = await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)

    assert restored.json()["tags"] == ["keep"]


async def test_a_tag_that_grows_in_lower_case_is_refused_and_not_cut(
    client, headers_a, supplier
):
    response = await client.post(
        "/api/invoices",
        json={
            "number": "1",
            "supplier_id": supplier["id"],
            "issue_date": "2026-03-15",
            "base_amount": "1.00",
            "tax_amount": "0.00",
            "total_amount": "1.00",
            "tags": ["großhändler für straßenbau 202"],  # 30 letters, 32 once in lower case
        },
        headers=headers_a,
    )

    assert response.status_code == 422
