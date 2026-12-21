from __future__ import annotations

import sqlite3

import pytest

import db
import serve


def test_a_missing_job_does_not_leave_its_connection_open(tmp_path, monkeypatch):
    app = serve.create_app(tmp_path / "jobs.db")
    opened = []
    connect = db.connect

    def tracked(*args):
        opened.append(connect(*args))
        return opened[-1]

    monkeypatch.setattr(db, "connect", tracked)
    assert app.test_client().get("/job/nope/coverletter").status_code == 404
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")
