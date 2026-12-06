"""Offline tests for Echelon's evaluation engine.

These cover the deterministic parts of the pipeline — static analysis,
scoring, plagiarism detection and LLM-response parsing — so they run
without any API keys.
"""

from pathlib import Path

import pytest

from src.analyzer import analyze_code, analyze_python_code, assess_naming
from src.plagiarism import compute_pair_similarity
from src.scoring import WEIGHTS, compute_overall_score, get_verdict
from src.ts_analyzer import analyze_code_treesitter
from src.utils import detect_language, parse_llm_response

SAMPLES = Path(__file__).resolve().parent.parent / "test_samples"


def read(name: str) -> str:
    return (SAMPLES / name).read_text()


# ---------- Static analysis ----------

class TestPythonAnalysis:
    def test_good_sample_is_valid_and_documented(self):
        result = analyze_python_code(read("python_stack_excellent.py"))
        assert result["is_valid_syntax"] is True
        assert result["has_docstrings"] is True
        assert result["functions"] or result["classes"]

    def test_string_docstring_is_detected(self):
        code = 'def f():\n    """Explain f."""\n    return 1\n'
        assert analyze_python_code(code)["has_docstrings"] is True

    def test_non_string_first_statement_is_not_a_docstring(self):
        code = "def f():\n    42\n    return 1\n"
        assert analyze_python_code(code)["has_docstrings"] is False

    def test_syntax_error_is_reported_not_raised(self):
        result = analyze_python_code("def broken(:\n    pass")
        assert result["is_valid_syntax"] is False

    def test_analyze_code_routes_python(self):
        result = analyze_code(read("python_two_sum_excellent.py"), "Python")
        assert result is not None
        assert result["is_valid_syntax"] is True


@pytest.mark.parametrize(
    "filename, language",
    [
        ("javascript_palindrome_good.js", "JavaScript"),
        ("java_binary_search.java", "Java"),
        ("go_concurrent_sum.go", "Go"),
    ],
)
def test_treesitter_languages_are_analyzed(filename, language):
    result = analyze_code_treesitter(read(filename), language)
    assert result is not None, f"{language} analysis returned None — is tree-sitter-language-pack installed?"
    assert result["is_valid_syntax"] is True
    assert result["total_lines"] > 0
    assert result["functions"]


def test_cpp_is_parsed():
    result = analyze_code_treesitter(read("cpp_linked_list.cpp"), "C++")
    assert result is not None
    assert result["is_valid_syntax"] is True
    assert "LinkedList" in result["classes"]


CPP_SHAPES = """
int add(int a, int b) { return a + b; }
int* make() { return nullptr; }
int& ref() { static int x; return x; }
class Box {
  public:
    Box() {}
    ~Box() {}
    bool* find(int x) const { return nullptr; }
};
void Box::outside() {}
"""


def test_cpp_function_names_are_extracted():
    functions = analyze_code_treesitter(CPP_SHAPES, "C++")["functions"]
    for expected in ["add", "make", "ref", "Box", "~Box", "find", "Box::outside"]:
        assert expected in functions


def test_cpp_sample_methods_are_found():
    functions = analyze_code_treesitter(read("cpp_linked_list.cpp"), "C++")["functions"]
    assert "insertHead" in functions
    assert "deleteValue" in functions


def test_c_function_names_are_extracted():
    code = "#include <stdio.h>\nstatic int square(int n) { return n * n; }\nint main(void) { return square(2); }"
    functions = analyze_code_treesitter(code, "C")["functions"]
    assert functions == ["square", "main"]


def test_unsupported_language_degrades_gracefully():
    assert analyze_code("print 'hi'", "COBOL") is None


@pytest.mark.parametrize(
    "names, expected",
    [
        ([], "N/A"),
        (["total", "count", "result"], "good"),
        (["total", "count", "result", "a"], "mixed"),
        (["a", "b", "c", "total"], "poor"),
    ],
)
def test_assess_naming(names, expected):
    assert assess_naming(names) == expected


# ---------- Scoring ----------

def test_weights_sum_to_one():
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_overall_score_is_weighted_average():
    all_80 = {key: {"score": 80} for key in WEIGHTS}
    assert compute_overall_score(all_80) == 80


def test_missing_dimensions_count_as_zero():
    only_correctness = {"correctness": {"score": 100}}
    assert compute_overall_score(only_correctness) == 30


@pytest.mark.parametrize(
    "score, label",
    [(95, "Excellent"), (85, "Excellent"), (70, "Strong"), (50, "Acceptable"), (30, "Weak"), (5, "Poor")],
)
def test_verdict_bands(score, label):
    assert get_verdict(score)[0] == label


# ---------- Plagiarism ----------

def test_identical_code_is_flagged_high():
    code = read("python_two_sum_excellent.py")
    result = compute_pair_similarity(code, code, "Python")
    assert result["overall"] == pytest.approx(100.0, abs=0.5)
    assert result["flag"] == "high"


def test_different_code_is_not_flagged_high():
    result = compute_pair_similarity(
        read("python_two_sum_excellent.py"), read("python_stack_excellent.py"), "Python"
    )
    assert result["flag"] != "high"


def test_non_python_skips_structural_layer():
    js = read("javascript_palindrome_good.js")
    assert compute_pair_similarity(js, js, "JavaScript")["structural_sim"] is None


# ---------- Utilities ----------

@pytest.mark.parametrize(
    "filename, language",
    [("main.py", "Python"), ("app.tsx", "TypeScript"), ("Main.java", "Java"), ("lib.rs", "Rust"), ("notes.txt", "Unknown")],
)
def test_detect_language(filename, language):
    assert detect_language(filename) == language


def test_parse_llm_response_strips_fences():
    raw = '```json\n{"dimensions": {"correctness": {"score": "88.6"}}}\n```'
    parsed = parse_llm_response(raw)
    assert parsed["dimensions"]["correctness"]["score"] == 88


def test_parse_llm_response_never_raises_on_garbage():
    parsed = parse_llm_response("the model returned prose, not JSON")
    assert parsed.get("error") is True
