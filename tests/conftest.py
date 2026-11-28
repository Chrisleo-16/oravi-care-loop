import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import seed as seedmod  # noqa: E402
from app import create_app  # noqa: E402


@pytest.fixture
def dbpath(tmp_path):
    p = str(tmp_path / "test.db")
    seedmod.seed(p).close()
    return p


@pytest.fixture
def conn(dbpath):
    import db
    c = db.connect(dbpath)
    yield c
    c.close()


@pytest.fixture
def client(dbpath):
    app = create_app(dbpath, testing=True)
    return app.test_client()


def login(client, who, pin):
    return client.post("/login", data={"who": who, "pin": pin}, follow_redirects=False)


def login_nurse(client):
    return login(client, "1", "1111")


def login_doctor(client):
    return login(client, "4", "4444")


def login_patient(client):
    return login(client, "c:103", "7777")
