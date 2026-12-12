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
