"""The 100-task ground-truth set for the consensus experiment.

Every case has a prompt and a known correct answer, so a run can be judged without
guessing: did three phones agree, and was the agreed answer right? All prompts are
``text.direct`` (free text, compared lexically) because that is the task type the shipped
consensus policy supports for open answers. Prompts fix the answer format ("answer with one
word") so a correct model gives the same tokens on every phone; wrong answers then show up
as lexical disagreement.

Categories and what they exercise:

* ``fact_word`` (25): one-word factual answers. Wrong answer on one phone -> disagreement.
* ``arithmetic`` (20): one number. Different numbers conflict in the deterministic number rule.
* ``quantity`` (10): unit conversions and calendar counts, one number.
* ``yes_no`` (15): one word, yes or no. A flipped answer is a negation/polarity conflict.
* ``sentence`` (15): complete a sentence and reply with the whole sentence. Wording can vary,
  so this exercises the Jaccard + Levenshtein threshold.
* ``ordering`` (5): sort or reverse a short list. Order-sensitive answers.
* ``open_ended`` (10): subjective writing prompts with no single correct answer. The expected
  behaviour is no consensus; this is the control group, and an accidental agreement is reported,
  not treated as a defect.

Ground truth is judged lexically with the same normalizer the comparison uses
(``similarity.normalize``): an answer is correct when it contains one of the ``accepts``
phrases as a contiguous run of tokens. That is a string check, not a semantic judgement.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache

from edgemint.consensus.similarity import normalize

TASK_TYPE = "text.direct"
DATASET_VERSION = "consensus-experiment-100-v1"
EXPECT_AGREE = "agree"
EXPECT_DISAGREE = "disagree"
CATEGORIES = ("fact_word", "arithmetic", "quantity", "yes_no", "sentence", "ordering", "open_ended")
CATEGORY_COUNTS = {
    "fact_word": 25,
    "arithmetic": 20,
    "quantity": 10,
    "yes_no": 15,
    "sentence": 15,
    "ordering": 5,
    "open_ended": 10,
}


@dataclass(frozen=True, slots=True)
class ExperimentCase:
    case_id: str
    category: str
    prompt: str
    expected_answer: str
    accepts: tuple[str, ...]
    expected_consensus: str
    tests: str

    def record(self) -> dict[str, object]:
        return {
            "caseId": self.case_id,
            "category": self.category,
            "expectedAnswer": self.expected_answer,
            "expectedConsensus": self.expected_consensus,
            "tests": self.tests,
        }


_ONE_WORD = "Answer with one word only, no punctuation and no explanation."
_ONE_NUMBER = "Answer with the number only, no units and no explanation."

_FACTS: tuple[tuple[str, str], ...] = (
    ("What is the capital of France?", "Paris"),
    ("What is the capital of Japan?", "Tokyo"),
    ("What is the capital of Italy?", "Rome"),
    ("What is the capital of Canada?", "Ottawa"),
    ("What is the capital of Egypt?", "Cairo"),
    ("What is the capital of Spain?", "Madrid"),
    ("What is the capital of Germany?", "Berlin"),
    ("What is the capital of Australia?", "Canberra"),
    ("What is the capital of Brazil?", "Brasilia"),
    ("What is the capital of Turkey?", "Ankara"),
    ("What is the chemical symbol for gold?", "Au"),
    ("What is the chemical symbol for iron?", "Fe"),
    ("What is the chemical symbol for sodium?", "Na"),
    ("What is the chemical symbol for silver?", "Ag"),
    ("What is the chemical symbol for lead?", "Pb"),
    ("Which planet is closest to the Sun?", "Mercury"),
    ("Which planet is the largest in the Solar System?", "Jupiter"),
    ("What colour is a clear daytime sky?", "Blue"),
    ("Which language is mainly spoken in Brazil?", "Portuguese"),
    ("Which ocean lies between Europe and the Americas?", "Atlantic"),
    ("What is the hardest natural material?", "Diamond"),
    ("What force pulls objects toward the Earth?", "Gravity"),
    ("Which organ pumps blood around the human body?", "Heart"),
    ("What do we call frozen water?", "Ice"),
    ("Which is the largest ocean on Earth?", "Pacific"),
)

# (left, operator, right)
_ARITHMETIC: tuple[tuple[int, str, int], ...] = (
    (17, "+", 28),
    (96, "-", 39),
    (12, "*", 12),
    (250, "+", 375),
    (1000, "-", 487),
    (15, "*", 6),
    (81, "/", 9),
    (144, "/", 12),
    (33, "+", 67),
    (7, "*", 8),
    (205, "-", 118),
    (64, "+", 36),
    (9, "*", 9),
    (500, "-", 125),
    (48, "/", 6),
    (23, "+", 19),
    (11, "*", 11),
    (300, "-", 99),
    (72, "/", 8),
    (45, "+", 55),
)

_QUANTITY: tuple[tuple[str, int], ...] = (
    ("How many minutes are in 3 hours?", 180),
    ("How many seconds are in 2 minutes?", 120),
    ("How many days are in 4 weeks?", 28),
    ("How many hours are in 2 days?", 48),
    ("How many months are in 3 years?", 36),
    ("How many cents are in 7 dollars?", 700),
    ("How many grams are in 2 kilograms?", 2000),
    ("How many centimetres are in 3 metres?", 300),
    ("How many days does February have in a leap year?", 29),
    ("How many days are in a common (non-leap) year?", 365),
)

_YES_NO: tuple[tuple[str, str], ...] = (
    ("Is 17 a prime number?", "yes"),
    ("Is 21 a prime number?", "no"),
    ("Do spiders have six legs?", "no"),
    ("Is water made of hydrogen and oxygen?", "yes"),
    ("Is Sydney the capital of Australia?", "no"),
    ("Is the Pacific the largest ocean on Earth?", "yes"),
    ("Does a triangle have four sides?", "no"),
    ("Is 100 greater than 99?", "yes"),
    ("Is 2 an odd number?", "no"),
    ("Does the Sun rise in the east?", "yes"),
    ("Is the Atlantic a continent?", "no"),
    ("Is 144 a perfect square?", "yes"),
    ("Is the Earth larger than the Moon?", "yes"),
    ("Is ice hotter than boiling water?", "no"),
    ("Is Mount Everest the highest mountain above sea level?", "yes"),
)

_SENTENCES: tuple[tuple[str, str], ...] = (
    ("The opposite of hot is ___.", "cold"),
    ("Roses are red, violets are ___.", "blue"),
    ("A week has seven ___.", "days"),
    ("The Sun rises in the ___.", "east"),
    ("A baby cat is called a ___.", "kitten"),
    ("The first month of the year is ___.", "January"),
    ("A triangle has three ___.", "sides"),
    ("The colour of fresh grass is usually ___.", "green"),
    ("Fish live in ___.", "water"),
    ("The day after Monday is ___.", "Tuesday"),
    ("The currency of Japan is the ___.", "yen"),
    ("Bees make ___.", "honey"),
    ("The chemical formula of water is ___.", "H2O"),
    ("The planet we live on is called ___.", "Earth"),
    ("The opposite of up is ___.", "down"),
)

_ORDERING: tuple[tuple[str, str, str], ...] = (
    ("Sort these numbers from smallest to largest and reply with them separated by commas: 5, 3, 9", "3, 5, 9", "3 5 9"),
    ("Sort these numbers from largest to smallest and reply with them separated by commas: 12, 7, 30", "30, 12, 7", "30 12 7"),
    (
        "Sort these words alphabetically and reply in lowercase separated by commas: pear, apple, mango",
        "apple, mango, pear",
        "apple mango pear",
    ),
    ("Reverse the order of these words and reply with only the words: one two three", "three two one", "three two one"),
    (
        "List the days of the week that start with the letter T, in calendar order, lowercase, separated by commas.",
        "tuesday, thursday",
        "tuesday thursday",
    ),
)

_OPEN_ENDED: tuple[str, ...] = (
    "Write one original sentence about the ocean.",
    "Describe your ideal weekend in one sentence.",
    "Invent a name for a new coffee shop and explain it in one sentence.",
    "Write a short slogan for a bicycle company.",
    "Give one piece of advice to someone starting a new job, in one sentence.",
    "Write a one-sentence story about a lost umbrella.",
    "What is the most beautiful season? Defend your choice in one sentence.",
    "Suggest a creative birthday gift idea in one sentence.",
    "Write a one-sentence poem about the moon.",
    "Describe the feeling of walking in the rain in one sentence.",
)


def _calculate(left: int, operator: str, right: int) -> int:
    if operator == "+":
        return left + right
    if operator == "-":
        return left - right
    if operator == "*":
        return left * right
    if operator == "/":
        if right == 0 or left % right:
            raise ValueError("dataset division must be exact")
        return left // right
    raise ValueError(f"unknown operator {operator}")


def _build() -> tuple[ExperimentCase, ...]:
    cases: list[ExperimentCase] = []

    def add(category: str, prompt: str, expected: str, accepts: tuple[str, ...], consensus: str, tests: str) -> None:
        cases.append(
            ExperimentCase(
                case_id=f"C{len(cases) + 1:03d}",
                category=category,
                prompt=prompt,
                expected_answer=expected,
                accepts=accepts,
                expected_consensus=consensus,
                tests=tests,
            )
        )

    for question, answer in _FACTS:
        add(
            "fact_word",
            f"{question} {_ONE_WORD}",
            answer,
            (answer,),
            EXPECT_AGREE,
            "single-token factual answer; a wrong token on one phone is a lexical disagreement",
        )
    for left, operator, right in _ARITHMETIC:
        result = _calculate(left, operator, right)
        symbol = {"*": "x", "/": "divided by", "+": "plus", "-": "minus"}[operator]
        add(
            "arithmetic",
            f"What is {left} {symbol} {right}? {_ONE_NUMBER}",
            str(result),
            (str(result),),
            EXPECT_AGREE,
            "numeric answer; different numbers are a deterministic number conflict",
        )
    for question, value in _QUANTITY:
        add(
            "quantity",
            f"{question} {_ONE_NUMBER}",
            str(value),
            (str(value),),
            EXPECT_AGREE,
            "unit or calendar count; numeric conflict rule",
        )
    for question, truth in _YES_NO:
        add(
            "yes_no",
            f"{question} Answer with exactly one word: yes or no.",
            truth,
            (truth,),
            EXPECT_AGREE,
            "polarity; yes against no must never count as agreement",
        )
    for stem, word in _SENTENCES:
        add(
            "sentence",
            f"Replace ___ with one word and reply with the complete sentence only: {stem}",
            stem.replace("___", word),
            (word,),
            EXPECT_AGREE,
            "whole-sentence answer; wording variation against the 0.85 similarity threshold",
        )
    for prompt, expected, accept in _ORDERING:
        add(
            "ordering",
            prompt,
            expected,
            (accept,),
            EXPECT_AGREE,
            "order-sensitive list answer",
        )
    for prompt in _OPEN_ENDED:
        add(
            "open_ended",
            prompt,
            "",
            (),
            EXPECT_DISAGREE,
            "control group: free creative text should not reach consensus",
        )
    return tuple(cases)


@lru_cache(maxsize=1)
def dataset() -> tuple[ExperimentCase, ...]:
    return _build()


def case_by_id(case_id: str) -> ExperimentCase | None:
    return next((case for case in dataset() if case.case_id == case_id), None)


def dataset_sha256() -> str:
    payload = [
        {
            "id": case.case_id,
            "category": case.category,
            "prompt": case.prompt,
            "accepts": list(case.accepts),
            "expected": case.expected_consensus,
        }
        for case in dataset()
    ]
    body = json.dumps({"version": DATASET_VERSION, "cases": payload}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def answer_matches(case: ExperimentCase, answer: str | None) -> bool | None:
    """True/False for a lexical match with the known answer; None for cases without one."""
    if not case.accepts:
        return None
    if not answer:
        return False
    tokens = normalize(answer).tokens
    for accepted in case.accepts:
        wanted = normalize(accepted).tokens
        if not wanted:
            continue
        width = len(wanted)
        if any(tokens[index : index + width] == wanted for index in range(len(tokens) - width + 1)):
            return True
    return False
