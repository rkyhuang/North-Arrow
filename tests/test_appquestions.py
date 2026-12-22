import appquestions
from appquestions import QA


def test_heading_in_last_answer_survives_reload(tmp_path, monkeypatch, job_factory):
    monkeypatch.setattr(appquestions, "_OUT_DIR", tmp_path)
    job = job_factory()
    qa = QA("abc123", "What changed?", "A new workflow.\n\n### Impact\nFewer errors.")
    appquestions._save_qas(job, [qa])

    assert appquestions.list_answers(job) == [qa]


def test_deleting_another_question_preserves_headings(tmp_path, monkeypatch, job_factory):
    monkeypatch.setattr(appquestions, "_OUT_DIR", tmp_path)
    job = job_factory()
    first = QA("first", "Describe a project.", "### Goal\nAutomation\n### Result\nTime saved")
    second = QA("second", "What did you learn?\n### Follow-up\nGive an example.", "Ask for feedback.")
    appquestions._save_qas(job, [first, second])

    assert appquestions.list_answers(job) == [first, second]
    assert appquestions.delete_answer(job, second.id)
    assert appquestions.list_answers(job) == [first]


def test_blank_line_heading_in_question_survives_reload_and_delete(tmp_path, monkeypatch, job_factory):
    monkeypatch.setattr(appquestions, "_OUT_DIR", tmp_path)
    job = job_factory()
    first = QA("first", "Q1", "A1")
    second = QA("second", "Part one\n\n### Part two\nmore", "A2")
    appquestions._save_qas(job, [first, second])

    assert appquestions.list_answers(job) == [first, second]
    assert appquestions.delete_answer(job, second.id)
    assert appquestions.list_answers(job) == [first]


def test_escaped_heading_in_question_round_trips(tmp_path, monkeypatch, job_factory):
    monkeypatch.setattr(appquestions, "_OUT_DIR", tmp_path)
    job = job_factory()
    qa = QA("one", "First\n\\### escaped\n\\\\### double\n\n### heading", "answer")
    appquestions._save_qas(job, [qa])
    assert appquestions.list_answers(job) == [qa]


def test_legacy_escaped_question_is_not_reinterpreted():
    body = "### First\n\\### escaped\n<!-- id:one -->\nanswer\n"
    assert appquestions._parse_qas(body) == [QA("one", "First\n\\### escaped", "answer")]


def test_legacy_multiline_question_keeps_original_interpretation():
    body = "### Q1\n<!-- id:first -->\nA1\n\n### Part one\n\n### Part two\nmore\n<!-- id:second -->\nA2\n"
    assert appquestions._parse_qas(body) == [
        QA("first", "Q1", "A1"), QA("second", "Part one\n\n### Part two\nmore", "A2")
    ]
