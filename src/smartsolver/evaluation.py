"""MCQ accuracy evaluation harness and representative CCBP benchmark dataset."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from smartsolver.ai.gemini import GeminiClient
from smartsolver.solvers.mcq import solve_mcq_or_fill_blank


@dataclass(frozen=True)
class BenchmarkQuestion:
    question_id: str
    category: str
    extracted_data: dict[str, Any]
    expected_ids: list[int] = field(default_factory=list)
    expected_fill_values: list[str] = field(default_factory=list)


@dataclass
class EvaluationMetrics:
    total_evaluated: int = 0
    correct_answers: int = 0
    incorrect_answers: int = 0
    uncertain_answers: int = 0
    selection_mapping_failures: int = 0
    extraction_failures: int = 0

    @property
    def accuracy_pct(self) -> float:
        if self.total_evaluated <= 0:
            return 0.0
        return round((self.correct_answers / self.total_evaluated) * 100.0, 2)


class _EvalTab:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        self.selected: set[int] = set()
        self.filled: list[str] = []

    def bring_to_front(self) -> None:
        return None

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def evaluate(self, script: str, arg=None):
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            return self._data
        if "aria-checked" in script:
            for oid in range(len(self._data.get("options") or [])):
                if f'[data-bot-opt-id="{oid}"]' in script:
                    return oid in self.selected
            return False
        if "document.querySelectorAll('[data-bot-blank-id]')" in script and arg is None:
            return bool(self.filled)
        if "_FILL_BLANKS_JS" in script or "data-bot-blank-id" in script and isinstance(arg, list):
            idx, val = arg
            while len(self.filled) <= idx:
                self.filled.append("")
            self.filled[idx] = val
            return None
        if "dispatchEvent" in script and "data-bot-opt-id" in script:
            for oid in range(len(self._data.get("options") or [])):
                if f'[data-bot-opt-id="{oid}"]' in script:
                    is_multi = bool(self._data.get("isMultiSelectHint"))
                    if not is_multi:
                        self.selected.clear()
                    if oid in self.selected and is_multi:
                        self.selected.remove(oid)
                    else:
                        self.selected.add(oid)
                    return None
        return None

    def locator(self, selector: str):
        tab = self

        class _Loc:
            @property
            def first(self):
                return self

            def count(self) -> int:
                return 1

            def scroll_into_view_if_needed(self, timeout: int = 1200) -> None:
                return None

            def locator(self, _sub: str):
                return self

            def click(self, timeout: int = 800) -> None:
                for oid in range(len(tab._data.get("options") or [])):
                    if f'"{oid}"' in selector:
                        is_multi = bool(tab._data.get("isMultiSelectHint"))
                        if not is_multi:
                            tab.selected.clear()
                        if oid in tab.selected and is_multi:
                            tab.selected.remove(oid)
                        else:
                            tab.selected.add(oid)
                        return

        return _Loc()


def build_representative_ccbp_dataset() -> list[BenchmarkQuestion]:
    """Representative 8-category CCBP MCQ benchmark dataset with authoritative expected answers."""
    def _opts(items: list[str], input_type: str = "radio") -> list[dict[str, Any]]:
        return [
            {
                "id": i,
                "text": txt,
                "rawText": txt,
                "inputType": input_type,
                "rect": {"left": 100, "top": 150 + i * 50, "width": 300, "height": 36},
            }
            for i, txt in enumerate(items)
        ]

    return [
        BenchmarkQuestion(
            question_id="CCBP-STD-01",
            category="standard_single",
            extracted_data={
                "questionText": "Which data structure in Python preserves insertion order and allows duplicate values?",
                "codeText": "",
                "options": _opts(["set", "list", "frozenset", "dict keys"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        BenchmarkQuestion(
            question_id="CCBP-MULTI-02",
            category="multiple_answer",
            extracted_data={
                "questionText": "Select all immutable built-in types in Python.",
                "codeText": "",
                "options": _opts(["tuple", "list", "str", "dict"], input_type="checkbox"),
                "blanks": [],
                "isMultiSelectHint": True,
            },
            expected_ids=[0, 2],
        ),
        BenchmarkQuestion(
            question_id="CCBP-CODE-03",
            category="code_output",
            extracted_data={
                "questionText": "What is the output of the following Python code?",
                "codeText": "x = [1, 2, 3]\ny = x\ny.append(4)\nprint(len(x), len(y))",
                "options": _opts(["3 4", "4 4", "4 3", "Error"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        BenchmarkQuestion(
            question_id="CCBP-CONCEPT-04",
            category="python_concept",
            extracted_data={
                "questionText": "What does `dict.get(key, default)` return when `key` is absent from the dictionary?",
                "codeText": "",
                "options": _opts(["Raises KeyError", "Returns None always", "Returns default", "Inserts key into dict"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],
        ),
        BenchmarkQuestion(
            question_id="CCBP-NEG-05",
            category="negative_worded",
            extracted_data={
                "questionText": "Which of the following is NOT a valid Python variable name?",
                "codeText": "",
                "options": _opts(["_total_1", "count2", "2count", "userName"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],
        ),
        BenchmarkQuestion(
            question_id="CCBP-SIMILAR-06",
            category="similar_options",
            extracted_data={
                "questionText": "What is printed by `print(10 ** 2)`?",
                "codeText": "print(10 ** 2)",
                "options": _opts(["10", "100", "1000", "20"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        BenchmarkQuestion(
            question_id="CCBP-SNIPPET-07",
            category="code_snippet",
            extracted_data={
                "questionText": "What is the output of the slicing expression?",
                "codeText": "s = 'abcdef'\nprint(s[1:5:2])",
                "options": _opts(["bd", "bce", "bdf", "ac"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[0],
        ),
        BenchmarkQuestion(
            question_id="CCBP-BLANK-08",
            category="fill_in_blank",
            extracted_data={
                "questionText": "Complete the statement to remove all items from dictionary d: d.[___BLANK_0___]()",
                "codeText": "",
                "options": [],
                "blanks": [{"id": 0, "placeholder": "method", "value": ""}],
                "isMultiSelectHint": False,
            },
            expected_fill_values=["clear"],
        ),
    ]


def build_long_question_dataset() -> list[BenchmarkQuestion]:
    """20 long-form CCBP MCQ regression cases with independently verified answers."""
    def _opts(items: list[str], input_type: str = "radio") -> list[dict[str, Any]]:
        return [
            {
                "id": i,
                "text": txt,
                "rawText": txt,
                "inputType": input_type,
                "visible": True,
                "rect": {"left": 100, "top": 150 + i * 50, "width": 320, "height": 36},
            }
            for i, txt in enumerate(items)
        ]

    filler_intro = "Context Background: In a multi-stage data pipeline, records pass through validation, normalization, aggregation, and reporting steps before final persistence. " * 25  # ~3700 chars
    very_long_intro = filler_intro * 3  # > 11,000 chars (exceeds old 8000-char cliff)

    return [
        # 1-2: Long Python code-output questions (> 8000 chars)
        BenchmarkQuestion(
            question_id="LONG-CODE-01",
            category="long_python_code_output",
            extracted_data={
                "questionText": very_long_intro + "\n\nTrace the exact output after processing the list:\nTrailing condition: Only count elements strictly greater than 2.",
                "paragraphs": [very_long_intro, "Trace the exact output after processing the list:", "Trailing condition: Only count elements strictly greater than 2."],
                "codeBlocks": ["nums = [1, 2, 3, 4, 5]\nres = [n * 2 for n in nums if n > 2]\nprint(sum(res))"],
                "codeText": "nums = [1, 2, 3, 4, 5]\nres = [n * 2 for n in nums if n > 2]\nprint(sum(res))",
                "options": _opts(["18", "24", "30", "12"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # (3+4+5)*2 = 24
        ),
        BenchmarkQuestion(
            question_id="LONG-CODE-02",
            category="long_python_code_output",
            extracted_data={
                "questionText": filler_intro + "\nEvaluate the recursive/accumulator function output carefully.",
                "paragraphs": [filler_intro, "Evaluate the recursive/accumulator function output carefully."],
                "codeBlocks": ["def fn(a, b=None):\n    if b is None:\n        b = []\n    b.append(a)\n    return b\nprint(len(fn(1)), len(fn(2)))"],
                "codeText": "def fn(a, b=None):\n    if b is None:\n        b = []\n    b.append(a)\n    return b\nprint(len(fn(1)), len(fn(2)))",
                "options": _opts(["1 2", "1 1", "2 2", "0 1"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # 1 1
        ),
        # 3-4: Long questions with critical conditions at the very end
        BenchmarkQuestion(
            question_id="LONG-ENDCOND-03",
            category="long_condition_at_end",
            extracted_data={
                "questionText": very_long_intro + "\nAssume a dictionary mapping keys to counts is created.\nCRITICAL CONDITION AT END: Return the key with the MINIMUM value, EXCEPT ignore keys starting with '_'.",
                "paragraphs": [very_long_intro, "Assume a dictionary mapping keys to counts is created.", "CRITICAL CONDITION AT END: Return the key with the MINIMUM value, EXCEPT ignore keys starting with '_'."],
                "codeBlocks": ["d = {'_tmp': 1, 'alpha': 5, 'beta': 2, 'gamma': 9}\nfiltered = {k: v for k, v in d.items() if not k.startswith('_')}\nprint(min(filtered, key=filtered.get))"],
                "codeText": "d = {'_tmp': 1, 'alpha': 5, 'beta': 2, 'gamma': 9}\nfiltered = {k: v for k, v in d.items() if not k.startswith('_')}\nprint(min(filtered, key=filtered.get))",
                "options": _opts(["_tmp", "alpha", "beta", "gamma"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],  # beta
        ),
        BenchmarkQuestion(
            question_id="LONG-ENDCOND-04",
            category="long_condition_at_end",
            extracted_data={
                "questionText": filler_intro + "\nEvaluate both expressions x and y.\nNOTE AT END: Output must represent integer floor division, NOT floating-point division.",
                "paragraphs": [filler_intro, "Evaluate both expressions x and y.", "NOTE AT END: Output must represent integer floor division, NOT floating-point division."],
                "codeBlocks": ["print(7 // 2, -7 // 2)"],
                "codeText": "print(7 // 2, -7 // 2)",
                "options": _opts(["3 -3", "3.5 -3.5", "3 -4", "4 -3"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],  # 3 -4
        ),
        # 5-6: Multi-paragraph questions
        BenchmarkQuestion(
            question_id="LONG-MULTI-PARA-05",
            category="multi_paragraph",
            extracted_data={
                "questionText": "Paragraph 1: Module M1 defines global variable count = 10.\n\nParagraph 2: Function outer() defines local variable count = 20.\n\nParagraph 3: Function inner() inside outer() reads count using `nonlocal count` and adds 5.\n\nParagraph 4: After calling inner() inside outer(), outer() returns count while module global remains unchanged.",
                "paragraphs": [
                    "Module M1 defines global variable count = 10.",
                    "Function outer() defines local variable count = 20.",
                    "Function inner() inside outer() reads count using `nonlocal count` and adds 5.",
                    "After calling inner() inside outer(), outer() returns count while module global remains unchanged.",
                ],
                "codeBlocks": ["count = 10\ndef outer():\n    count = 20\n    def inner():\n        nonlocal count\n        count += 5\n    inner()\n    return count\nprint(outer(), count)"],
                "codeText": "count = 10\ndef outer():\n    count = 20\n    def inner():\n        nonlocal count\n        count += 5\n    inner()\n    return count\nprint(outer(), count)",
                "options": _opts(["25 25", "25 10", "15 10", "20 10"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # 25 10
        ),
        BenchmarkQuestion(
            question_id="LONG-MULTI-PARA-06",
            category="multi_paragraph",
            extracted_data={
                "questionText": "Paragraph 1: Consider Python's Method Resolution Order (C3 linearization).\n\nParagraph 2: Class A defines `tag = 'A'`. Class B(A) defines `tag = 'B'`. Class C(A) leaves `tag` inherited.\n\nParagraph 3: Class D(C, B) inherits from C first, then B.\n\nParagraph 4: What is `D().tag`?",
                "paragraphs": [
                    "Consider Python's Method Resolution Order (C3 linearization).",
                    "Class A defines `tag = 'A'`. Class B(A) defines `tag = 'B'`. Class C(A) leaves `tag` inherited.",
                    "Class D(C, B) inherits from C first, then B.",
                    "What is `D().tag`?",
                ],
                "codeBlocks": ["class A: tag = 'A'\nclass B(A): tag = 'B'\nclass C(A): pass\nclass D(C, B): pass\nprint(D().tag)"],
                "codeText": "class A: tag = 'A'\nclass B(A): tag = 'B'\nclass C(A): pass\nclass D(C, B): pass\nprint(D().tag)",
                "options": _opts(["A", "B", "D", "TypeError"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # MRO: D -> C -> B -> A => 'B'
        ),
        # 7-8: Negative-worded long questions
        BenchmarkQuestion(
            question_id="LONG-NEG-07",
            category="negative_worded_long",
            extracted_data={
                "questionText": filler_intro + "\nWhich of the following statements about Python sets is INCORRECT?",
                "paragraphs": [filler_intro, "Which of the following statements about Python sets is INCORRECT?"],
                "options": _opts([
                    "Sets automatically deduplicate elements.",
                    "Set elements must be hashable.",
                    "Sets support indexing via s[0].",
                    "Membership testing `x in s` is O(1) average time.",
                ]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],
        ),
        BenchmarkQuestion(
            question_id="LONG-NEG-08",
            category="negative_worded_long",
            extracted_data={
                "questionText": filler_intro + "\nAll of the following EXCEPT one will create a shallow copy of list `arr = [1, 2, 3]`. Pick the FALSE option (which is NOT a copy).",
                "paragraphs": [filler_intro, "All of the following EXCEPT one will create a shallow copy of list `arr = [1, 2, 3]`. Pick the FALSE option (which is NOT a copy)."],
                "options": _opts(["arr.copy()", "arr[:]", "list(arr)", "b = arr"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[3],  # b = arr aliases, does not copy
        ),
        # 9-10: Questions containing tables
        BenchmarkQuestion(
            question_id="LONG-TABLE-09",
            category="table_question",
            extracted_data={
                "questionText": filler_intro + "\nBased on the SQL/Inventory table below, which SKU has total value (Qty * Price) equal to 600?",
                "paragraphs": [filler_intro, "Based on the SQL/Inventory table below, which SKU has total value (Qty * Price) equal to 600?"],
                "tables": ["SKU | Qty | Price\nS1 | 10 | 50\nS2 | 12 | 50\nS3 | 15 | 30\nS4 | 20 | 25"],
                "tablesText": "SKU | Qty | Price\nS1 | 10 | 50\nS2 | 12 | 50\nS3 | 15 | 30\nS4 | 20 | 25",
                "options": _opts(["S1", "S2", "S3", "S4"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # S2: 12 * 50 = 600
        ),
        BenchmarkQuestion(
            question_id="LONG-TABLE-10",
            category="table_question",
            extracted_data={
                "questionText": "Given the truth table below for boolean expression `NOT (A AND B) OR C`, what is the output for Row 3 (A=1, B=1, C=0)?",
                "paragraphs": ["Given the truth table below for boolean expression `NOT (A AND B) OR C`, what is the output for Row 3 (A=1, B=1, C=0)?"],
                "tables": ["Row | A | B | C\n1 | 0 | 1 | 0\n2 | 1 | 0 | 1\n3 | 1 | 1 | 0\n4 | 1 | 1 | 1"],
                "tablesText": "Row | A | B | C\n1 | 0 | 1 | 0\n2 | 1 | 0 | 1\n3 | 1 | 1 | 0\n4 | 1 | 1 | 1",
                "options": _opts(["True (1)", "False (0)", "None", "SyntaxError"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # NOT(1 and 1) or 0 = False
        ),
        # 11-12: Questions containing multiple code blocks
        BenchmarkQuestion(
            question_id="LONG-MULTICODE-11",
            category="multiple_code_blocks",
            extracted_data={
                "questionText": "Compare Code Block 1 and Code Block 2. What is printed by the final combined run?",
                "paragraphs": ["Compare Code Block 1 and Code Block 2. What is printed by the final combined run?"],
                "codeBlocks": [
                    "def transform(seq):\n    return [x + 1 for x in seq if x % 2 == 0]",
                    "data = [1, 2, 3, 4, 5]\nout = transform(data)\nprint(out)",
                ],
                "codeText": "def transform(seq):\n    return [x + 1 for x in seq if x % 2 == 0]\n\ndata = [1, 2, 3, 4, 5]\nout = transform(data)\nprint(out)",
                "options": _opts(["[2, 4]", "[3, 5]", "[2, 3, 4, 5]", "[1, 3, 5]"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # [3, 5]
        ),
        BenchmarkQuestion(
            question_id="LONG-MULTICODE-12",
            category="multiple_code_blocks",
            extracted_data={
                "questionText": filler_intro + "\nCode Block 1 initializes a dict; Code Block 2 mutates via setdefault and update.",
                "paragraphs": [filler_intro, "Code Block 1 initializes a dict; Code Block 2 mutates via setdefault and update."],
                "codeBlocks": [
                    "cfg = {'retries': 2, 'mode': 'fast'}",
                    "cfg.setdefault('retries', 5)\ncfg.update({'mode': 'safe'})\nprint(cfg['retries'], cfg['mode'])",
                ],
                "codeText": "cfg = {'retries': 2, 'mode': 'fast'}\n\ncfg.setdefault('retries', 5)\ncfg.update({'mode': 'safe'})\nprint(cfg['retries'], cfg['mode'])",
                "options": _opts(["5 safe", "2 fast", "2 safe", "5 fast"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[2],  # 2 safe
        ),
        # 13-14: Long input/output examples
        BenchmarkQuestion(
            question_id="LONG-IO-13",
            category="long_io_examples",
            extracted_data={
                "questionText": filler_intro + "\nInput Example 1:\n4\napple 10\nbanana 20\napple 5\ncherry 8\nExpected Output:\napple: 15\nbanana: 20\ncherry: 8\n\nWhich aggregation snippet produces this sorted summary?",
                "paragraphs": [filler_intro, "Input Example 1: 4 items -> summed by key and sorted alphabetically."],
                "codeBlocks": [
                    "agg = {}\nfor k, v in items:\n    agg[k] = agg.get(k, 0) + v\nfor k in sorted(agg):\n    print(f'{k}: {agg[k]}')"
                ],
                "options": _opts([
                    "agg[k] = v (overwrite)",
                    "agg[k] = agg.get(k, 0) + v with sorted(agg)",
                    "agg.setdefault(k, v) without addition",
                    "set(items)",
                ]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        BenchmarkQuestion(
            question_id="LONG-IO-14",
            category="long_io_examples",
            extracted_data={
                "questionText": "Given Sample Input:\n3\n1 2 3\n4 5 6\n7 8 9\nSample Output: 15 (sum of main diagonal 1+5+9). Which expression computes it for matrix M of size n?",
                "paragraphs": ["Given Sample Input 3x3 matrix and Sample Output 15 (main diagonal sum)."],
                "options": _opts([
                    "sum(M[i][i] for i in range(n))",
                    "sum(M[i][n - i] for i in range(n))",
                    "sum(M[0])",
                    "sum(M[i][0] for i in range(n))",
                ]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[0],
        ),
        # 15-16: Similar-looking options
        BenchmarkQuestion(
            question_id="LONG-SIMILAR-15",
            category="similar_options",
            extracted_data={
                "questionText": filler_intro + "\nWhat is `sum(range(1, 5))`?",
                "paragraphs": [filler_intro, "What is `sum(range(1, 5))`?"],
                "codeBlocks": ["print(sum(range(1, 5)))"],
                "options": _opts(["10", "100", "15", "14"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[0],  # 1+2+3+4 = 10
        ),
        BenchmarkQuestion(
            question_id="LONG-SIMILAR-16",
            category="similar_options",
            extracted_data={
                "questionText": "Trace `a, b = 3, 4; a, b = b, a + 0; print(a, b)`:",
                "codeBlocks": ["a, b = 3, 4\na, b = b, a\nprint(a, b)"],
                "options": _opts(["3 4", "4 3", "4 4", "3 3"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # 4 3
        ),
        # 17-18: Long questions with important exceptions
        BenchmarkQuestion(
            question_id="LONG-EXCEPT-17",
            category="important_exceptions",
            extracted_data={
                "questionText": very_long_intro + "\nException rule: In Python `try ... except ValueError ... else ... finally`, the `else` block runs ONLY IF no exception was raised in `try`, while `finally` ALWAYS runs.",
                "paragraphs": [very_long_intro, "In Python try/except/else/finally, if ValueError is raised in try, which blocks execute?"],
                "codeBlocks": ["try:\n    int('abc')\nexcept ValueError:\n    print('E', end=' ')\nelse:\n    print('L', end=' ')\nfinally:\n    print('F')"],
                "options": _opts(["E L F", "E F", "L F", "F"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],  # E F
        ),
        BenchmarkQuestion(
            question_id="LONG-EXCEPT-18",
            category="important_exceptions",
            extracted_data={
                "questionText": filler_intro + "\nIMPORTANT EXCEPTION: `tuple` itself is immutable, EXCEPT if it holds a mutable list inside: `t = ([1, 2], 3); t[0].append(4)`.",
                "paragraphs": [filler_intro, "What happens when `t = ([1, 2], 3); t[0].append(4); print(t)` runs?"],
                "codeBlocks": ["t = ([1, 2], 3)\nt[0].append(4)\nprint(t)"],
                "options": _opts(["TypeError", "([1, 2, 4], 3)", "([1, 2], 3)", "([1, 2], 4)"]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        # 19-20: Long questions with portal chrome stripped & multi-select checkboxes
        BenchmarkQuestion(
            question_id="LONG-CLEAN-19",
            category="irrelevant_portal_text_stripped",
            extracted_data={
                "questionText": "Evaluate `bool([])`, `bool([0])`, `bool('')`, `bool('0')`. Which outputs `True True`?",
                "paragraphs": ["Evaluate `bool([])`, `bool([0])`, `bool('')`, `bool('0')`. Which expression pair outputs `True True`?"],
                "codeBlocks": ["print(bool([0]), bool('0'))"],
                "options": _opts([
                    "bool([]), bool('')",
                    "bool([0]), bool('0')",
                    "bool([]), bool('0')",
                    "bool([0]), bool('')",
                ]),
                "blanks": [],
                "isMultiSelectHint": False,
            },
            expected_ids=[1],
        ),
        BenchmarkQuestion(
            question_id="LONG-MULTISELECT-20",
            category="long_multi_select",
            extracted_data={
                "questionText": filler_intro + "\nSelect ALL expressions below that evaluate to `True` in Python 3.",
                "paragraphs": [filler_intro, "Select ALL expressions below that evaluate to `True` in Python 3."],
                "options": _opts(["isinstance(True, int)", "0 == 0.0", "'a' in 'cat'", "[] is []"], input_type="checkbox"),
                "blanks": [],
                "isMultiSelectHint": True,
            },
            expected_ids=[0, 1, 2],
        ),
    ]


def evaluate_mcq_dataset(
    dataset: list[BenchmarkQuestion],
    gemini_factory: Callable[[BenchmarkQuestion], GeminiClient],
) -> EvaluationMetrics:
    """Evaluate `solve_mcq_or_fill_blank` against authoritative expected answers."""
    metrics = EvaluationMetrics()
    for item in dataset:
        metrics.total_evaluated += 1
        data = item.extracted_data
        if not data.get("options") and not data.get("blanks"):
            metrics.extraction_failures += 1
            continue

        tab = _EvalTab(data)
        client = gemini_factory(item)
        res = solve_mcq_or_fill_blank(tab, client, confirm_submit=False)

        if res.needs_manual_review or res.ambiguity_detected:
            metrics.uncertain_answers += 1
            continue
        if not res.ok:
            metrics.selection_mapping_failures += 1
            continue

        if item.expected_fill_values:
            actual_fills = [v.strip() for v in res.fill_values]
            if actual_fills == item.expected_fill_values:
                metrics.correct_answers += 1
            else:
                metrics.incorrect_answers += 1
        else:
            if sorted(res.selected_ids) == sorted(item.expected_ids):
                metrics.correct_answers += 1
            else:
                metrics.incorrect_answers += 1
    return metrics
