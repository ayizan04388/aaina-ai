import ast
import operator
from datetime import datetime, timedelta, timezone

from google.genai import types

from app.db import get_db, now_text

IST = timezone(timedelta(hours=5, minutes=30))
MAX_NOTES = 200

OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _calc(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _calc(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        left, right = _calc(node.left), _calc(node.right)
        if isinstance(node.op, ast.Pow) and (abs(left) > 1e6 or abs(right) > 100):
            raise ValueError("number bahut bada hai")
        return OPS[type(node.op)](left, right)
    raise ValueError("sirf numbers aur + - * / // % ** allowed hain")


def get_time(user_id):
    return {"time": datetime.now(IST).strftime("%A, %d %B %Y, %I:%M %p IST")}


def calculate(user_id, expression):
    if len(expression) > 200:
        raise ValueError("hisaab bahut lamba hai")
    result = _calc(ast.parse(expression, mode="eval").body)
    if isinstance(result, complex):
        raise ValueError("iska jawab real number nahi hai")
    if isinstance(result, float):
        result = round(result, 10)
    return {"result": str(result)}


def add_note(user_id, content):
    content = content.strip()
    if not content or len(content) > 1000:
        raise ValueError("note 1 se 1000 characters ka hona chahiye")
    with get_db() as db:
        count = db.execute(
            "SELECT COUNT(*) AS total FROM notes WHERE user_id = ?", (user_id,)
        ).fetchone()["total"]
        if count >= MAX_NOTES:
            raise ValueError("notes ki limit poori ho gayi hai")
        note_id = db.execute(
            "INSERT INTO notes (user_id, content, created_at) VALUES (?, ?, ?) RETURNING id",
            (user_id, content, now_text()),
        ).fetchone()["id"]
    return {"saved_note_id": note_id}


def list_notes(user_id):
    with get_db() as db:
        rows = db.execute(
            "SELECT id, content FROM notes WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()
    return {"notes": [dict(r) for r in rows]}


def delete_note(user_id, note_id):
    with get_db() as db:
        deleted = db.execute(
            "DELETE FROM notes WHERE id = ? AND user_id = ?", (int(note_id), user_id)
        ).rowcount
    return {"deleted": deleted == 1}


# Sirf yahi tools chal sakte hain, aur kuch nahi
ALLOWED_TOOLS = {
    "get_time": get_time,
    "calculate": calculate,
    "add_note": add_note,
    "list_notes": list_notes,
    "delete_note": delete_note,
}


def run_tool(name, args, user_id):
    func = ALLOWED_TOOLS.get(name)
    if func is None:
        return {"error": "ye tool allowed nahi hai"}
    try:
        return func(user_id, **(args or {}))
    except (ValueError, TypeError, SyntaxError, ArithmeticError, AttributeError) as e:
        return {"error": str(e)}


def _declare(name, description, **params):
    schema = None
    if params:
        schema = types.Schema(
            type="OBJECT",
            properties={
                key: types.Schema(type=kind, description=text)
                for key, (kind, text) in params.items()
            },
            required=list(params),
        )
    return types.FunctionDeclaration(
        name=name, description=description, parameters=schema
    )


TOOLS = [
    types.Tool(
        function_declarations=[
            _declare("get_time", "Get the current date, day and time in India."),
            _declare(
                "calculate",
                "Calculate a math expression exactly. Use this for all arithmetic.",
                expression=("STRING", "Only numbers and + - * / // % ** ( ), e.g. 18*250/100"),
            ),
            _declare(
                "add_note",
                "Save a note. Use only when the user asks to save or note something.",
                content=("STRING", "The text of the note"),
            ),
            _declare("list_notes", "Show all saved notes of the user, with their ids."),
            _declare(
                "delete_note",
                "Delete one note. Use only when the user clearly asks to delete it.",
                note_id=("INTEGER", "The id of the note, taken from list_notes"),
            ),
        ]
    )
]
