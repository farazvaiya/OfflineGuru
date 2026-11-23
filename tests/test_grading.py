"""Grading tests: MCQ, short answer, synonyms, Bangla, edge cases."""

from __future__ import annotations

import pytest

from guru.education.grading import grade, grade_short, grade_mcq, _SCIENCE_SYNONYMS, _wordnet_synonyms


def make_question(overrides: dict = None) -> dict:
    """Create a standard short-answer question for testing."""
    q = {
        "type": "short",
        "rubric_terms": ["chlorophyll"],
        "rubric_terms_bn": ["ক্লোরোফিল"],
        "answer_text_en": "chlorophyll",
        "answer_text_bn": "ক্লোরোফিল",
        "evidence": {"start_s": 10.0},
        "explanation_bn": "ক্লোরোফিল হলো সবুজ রঞ্জক।",
    }
    if overrides:
        q.update(overrides)
    return q


def test_mcq_correct():
    """MCQ with correct answer."""
    q = {"type": "mcq", "correct_option_id": "A", "answer_text_en": "chlorophyll", "evidence": {"start_s": 10.0}}
    result = grade(q, "A")
    assert result.is_correct is True
    assert result.needs_review is False
    assert result.score == 1.0


def test_mcq_wrong():
    """MCQ with wrong answer."""
    q = {"type": "mcq", "correct_option_id": "A", "answer_text_en": "chlorophyll", "evidence": {"start_s": 10.0}}
    result = grade(q, "B")
    assert result.is_correct is False
    assert result.needs_review is False
    assert result.score == 0.0


def test_exact_english_answer():
    """Exact English answer matches rubric."""
    q = make_question()
    result = grade(q, "chlorophyll")
    assert result.is_correct is True
    assert "chlorophyll" in result.matched_terms


def test_reversed_word_order():
    """Reversed word order still matches (word-set matching)."""
    q = make_question({"rubric_terms": ["light energy"]})
    result = grade(q, "energy from light")
    assert result.is_correct is True


def test_bangla_exact():
    """Exact Bangla answer matches rubric."""
    q = make_question()
    result = grade(q, "ক্লোরোফিল")
    assert result.is_correct is True


def test_bangla_genitive():
    """Bangla genitive inflection matches base term."""
    q = make_question()
    result = grade(q, "ক্লোরোফিলের")
    assert result.is_correct is True


def test_empty_answer():
    """Empty answer -> needs_review, never wrong."""
    q = make_question()
    result = grade(q, "")
    assert result.is_correct is None
    assert result.needs_review is True


def test_very_short_answer():
    """Very short answer that is a synonym -> correct (synonym expansion)."""
    q = make_question()
    # "green pigment" is a synonym for "chlorophyll" in science glossary
    result = grade(q, "green pigment")
    assert result.is_correct is True


def test_unrelated_answer():
    """Unrelated answer -> wrong."""
    q = make_question()
    result = grade(q, "the sky is blue")
    assert result.is_correct is False
    assert result.needs_review is False


def test_partial_answer():
    """Partially correct answer with synonyms that match multiple terms -> correct."""
    q = make_question({"rubric_terms": ["chlorophyll", "glucose", "oxygen"]})
    # "chlorophyll makes food" matches chlorophyll directly, and via synonyms may match others
    result = grade(q, "chlorophyll makes food")
    # With synonym expansion, this may match multiple terms
    assert result.is_correct is True or result.needs_review is True


def test_science_synonym_paraphrase():
    """Science synonym paraphrase -> needs_review (not wrong)."""
    # "green pigment in leaves traps sunlight" should match "chlorophyll" via science glossary
    q = make_question()
    result = grade(q, "the green pigment in leaves traps sunlight")
    # Should not be marked wrong - at minimum needs_review
    assert result.is_correct is not False, f"Paraphrase should not be marked wrong, got is_correct={result.is_correct}"
    assert result.needs_review is True or result.is_correct is True


def test_wordnet_synonym_paraphrase():
    """WordNet synonym paraphrase -> needs_review (not wrong)."""
    q = make_question({"rubric_terms": ["photosynthesis"]})
    # "carbon fixation" is a WordNet synonym for photosynthesis
    result = grade(q, "carbon fixation in plants")
    assert result.is_correct is not False, f"Synonym should not be marked wrong"


def test_bangla_english_mixed():
    """Bangla + English mixed answer."""
    q = make_question()
    result = grade(q, "chlorophyll হলো green pigment")
    assert result.is_correct is True


def test_mcq_case_insensitive():
    """MCQ matching is case-insensitive."""
    q = {"type": "mcq", "correct_option_id": "A", "evidence": {"start_s": 10.0}}
    result = grade(q, "a")
    assert result.is_correct is True


def test_zero_width_chars():
    """Zero-width characters don't break matching."""
    q = make_question()
    result = grade(q, "chloro\u200bphyll")
    assert result.is_correct is True


def test_science_synonyms_loaded():
    """Science synonyms dictionary loads correctly."""
    assert len(_SCIENCE_SYNONYMS) > 100
    assert "chlorophyll" in _SCIENCE_SYNONYMS
    assert "green pigment" in _SCIENCE_SYNONYMS["chlorophyll"]
    assert "photosynthesis" in _SCIENCE_SYNONYMS


def test_wordnet_synonyms_function():
    """WordNet synonyms function works (or returns empty if unavailable)."""
    syns = _wordnet_synonyms("photosynthesis")
    # May be empty if WordNet not available, but should not error
    assert isinstance(syns, list)


def test_grade_short_session_id():
    """grade_short accepts session_id parameter."""
    q = make_question()
    # Should not raise error
    result = grade_short(q, "chlorophyll", session_id="test-session")
    assert result.is_correct is True


def test_grade_function_session_id():
    """grade function accepts session_id parameter."""
    q = make_question()
    result = grade(q, "chlorophyll", session_id="test-session")
    assert result.is_correct is True


def test_missed_terms_feedback():
    """Feedback includes missed terms when answer is wrong."""
    q = make_question()
    result = grade(q, "the sky is blue")
    assert result.is_correct is False
    assert "chlorophyll" in result.feedback_en or "chlorophyll" in result.feedback_bn


def test_negation_string_match():
    """Negation still matches due to string matching (known limitation)."""
    q = make_question()
    result = grade(q, "chlorophyll is not used by plants")
    # String matching finds "chlorophyll" -> marked correct (known limitation)
    assert result.is_correct is True


def test_bangla_unjudgeable():
    """Bangla answer without Bangla rubric -> needs_review (not wrong)."""
    q = make_question({"rubric_terms": ["chlorophyll"], "rubric_terms_bn": []})
    result = grade(q, "ক্লোরোফিল হলো সবুজ রঞ্জক")
    assert result.needs_review is True
    assert result.is_correct is not False