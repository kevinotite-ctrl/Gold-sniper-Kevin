import sqlite3
from pathlib import Path

DB_PATH = Path("stem_tutor_stats.db")


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quiz_scores (
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                correct INTEGER NOT NULL DEFAULT 0,
                streak INTEGER NOT NULL DEFAULT 0,
                best_streak INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, subject)
            )
            """
        )
        conn.commit()


def record_answer(user_id: int, subject: str, is_correct: bool) -> dict:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT attempts, correct, streak, best_streak FROM quiz_scores WHERE user_id = ? AND subject = ?",
            (user_id, subject),
        ).fetchone()

        if row is None:
            attempts, correct, streak, best_streak = 0, 0, 0, 0
        else:
            attempts, correct, streak, best_streak = row

        attempts += 1
        if is_correct:
            correct += 1
            streak += 1
            best_streak = max(best_streak, streak)
        else:
            streak = 0

        conn.execute(
            """
            INSERT INTO quiz_scores (user_id, subject, attempts, correct, streak, best_streak)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, subject) DO UPDATE SET
                attempts = excluded.attempts,
                correct = excluded.correct,
                streak = excluded.streak,
                best_streak = excluded.best_streak
            """,
            (user_id, subject, attempts, correct, streak, best_streak),
        )
        conn.commit()

    accuracy = (correct / attempts * 100.0) if attempts else 0.0
    return {
        "attempts": attempts,
        "correct": correct,
        "streak": streak,
        "best_streak": best_streak,
        "accuracy": accuracy,
    }


def get_user_stats(user_id: int) -> list[dict]:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT subject, attempts, correct, streak, best_streak
            FROM quiz_scores
            WHERE user_id = ?
            ORDER BY subject ASC
            """,
            (user_id,),
        ).fetchall()

    results = []
    for subject, attempts, correct, streak, best_streak in rows:
        accuracy = (correct / attempts * 100.0) if attempts else 0.0
        results.append(
            {
                "subject": subject,
                "attempts": attempts,
                "correct": correct,
                "streak": streak,
                "best_streak": best_streak,
                "accuracy": accuracy,
            }
        )
    return results
