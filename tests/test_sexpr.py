from kicad_librarian import sexpr
from kicad_librarian.sexpr import Sym


def test_roundtrip_preserves_structure():
    text = '(a (b "x y" 1.27) (c "q\\"uote" yes) (d (e)))'
    tree = sexpr.parse(text)
    assert tree[0] == "a" and isinstance(tree[0], Sym)
    assert tree[1][1] == "x y" and not isinstance(tree[1][1], Sym)
    assert tree[2][1] == 'q"uote'
    again = sexpr.parse(sexpr.dumps(tree))
    assert again == tree


def test_quoted_vs_bare_kept():
    tree = sexpr.parse('(p "yes" yes)')
    out = sexpr.dumps(tree)
    assert out == '(p "yes" yes)'


def test_helpers():
    tree = sexpr.parse('(lib (name "X") (uri "/a") (disabled))')
    assert sexpr.value(tree, "name") == "X"
    assert sexpr.find(tree, "disabled") == ["disabled"]
    assert sexpr.value(tree, "missing", "d") == "d"
