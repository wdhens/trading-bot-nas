import nl_income_tax_2026 as t


def test_meta_and_counts():
    assert t.meta()["tax_year"] == 2026
    assert len(t.parameters()) == 40
    assert {r["article"] for r in t.parameters("2.10")} == {"2.10"}


def test_find():
    assert any(r["value"] == "€ 1.200" for r in t.find("zelfstandigenaftrek"))


def test_table_matches_formula():
    rows = t.table("2.10")
    assert rows[-3][3] == "8,10%" and rows[-2][3] == "37,56%" and rows[-1][3] == "49,50%"
    assert rows[-2][2] == "€ 3.149" and rows[-1][2] == "€ 18.001"


def test_box1_tax_is_continuous_at_the_limits():
    assert abs(t.box1_tax(38883) - t.box1_tax(38883.01)) < 1
    assert abs(t.box1_tax(78426) - t.box1_tax(78426.01)) < 1
    assert t.box1_tax(0) == 0
    assert t.box1_tax(50000) == round(3149 + (50000 - 38883) * 0.3756, 2)
