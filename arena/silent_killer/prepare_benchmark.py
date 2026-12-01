"""Build and ingest the 5-Task 'Silent Killer' Go + Postgres benchmark into AutoCode Arena."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARENA_CLI = ROOT / "tools/autocode_arena.py"

GO_MOD = """module example.com/silentkiller

go 1.21

require github.com/lib/pq v1.12.3
"""

GO_SUM = """github.com/lib/pq v1.12.3 h1:tTWxr2YLKwIvK90ZXEw8GP7UFHtcbTtty8zsI+YjrfQ=
github.com/lib/pq v1.12.3/go.mod h1:/p+8NSbOcwzAEI7wiMXFlgydTwcgTr3OSKMsD2BitpA=
"""

# Shared Postgres helper for oracle scripts: creates an isolated schema per run and drops it on exit.
PG_ORACLE_PREAMBLE = r"""import hashlib, json, os, subprocess, sys, uuid
from pathlib import Path

ws = Path(sys.argv[1]).resolve()
dsn = os.environ.get("PG_DSN", "host=/tmp dbname=postgres sslmode=disable")
schema = "sk_" + uuid.uuid4().hex[:12]

def psql(sql: str):
    subprocess.run(["psql", dsn, "-v", "ON_ERROR_STOP=1", "-c", sql], check=True, capture_output=True, text=True)

try:
    psql(f"CREATE SCHEMA {schema}")
    env = dict(os.environ)
    if "://" in dsn:
        env["PG_DSN"] = f"{dsn}&options=-csearch_path%3D{schema}" if "?" in dsn else f"{dsn}?options=-csearch_path%3D{schema}"
    else:
        env["PG_DSN"] = f"{dsn} search_path={schema}"
"""

PG_ORACLE_EPILOGUE = r"""finally:
    subprocess.run(["psql", dsn, "-c", f"DROP SCHEMA IF EXISTS {schema} CASCADE"], capture_output=True)
"""


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _task1() -> dict:
    base_files = {
        "go.mod": GO_MOD,
        "credits/credits.go": """package credits

import (
\t"context"
\t"database/sql"
\t"errors"
)

var ErrInsufficientCredits = errors.New("insufficient credits")

func InitSchema(db *sql.DB) error {
\t_, err := db.Exec(`
\t\tCREATE TABLE IF NOT EXISTS accounts (
\t\t\tuser_id TEXT PRIMARY KEY,
\t\t\tbalance INT NOT NULL
\t\t);
\t\tCREATE TABLE IF NOT EXISTS idempotency_keys (
\t\t\tkey TEXT PRIMARY KEY,
\t\t\tuser_id TEXT NOT NULL,
\t\t\tamount INT NOT NULL
\t\t);
\t`)
\treturn err
}

// ClaimCredits deducts amount from userID once per idempotencyKey.
func ClaimCredits(ctx context.Context, db *sql.DB, userID, idempotencyKey string, amount int) error {
\ttx, err := db.BeginTx(ctx, nil)
\tif err != nil {
\t\treturn err
\t}
\tdefer tx.Rollback()

\tvar existing int
\tif err := tx.QueryRowContext(ctx, `SELECT amount FROM idempotency_keys WHERE key = $1`, idempotencyKey).Scan(&existing); err == nil {
\t\treturn tx.Commit()
\t}
\tvar balance int
\tif err := tx.QueryRowContext(ctx, `SELECT balance FROM accounts WHERE user_id = $1`, userID).Scan(&balance); err != nil {
\t\treturn err
\t}
\tif balance < amount {
\t\treturn ErrInsufficientCredits
\t}
\tif _, err := tx.ExecContext(ctx, `UPDATE accounts SET balance = $1 WHERE user_id = $2`, balance-amount, userID); err != nil {
\t\treturn err
\t}
\tif _, err := tx.ExecContext(ctx, `INSERT INTO idempotency_keys (key, user_id, amount) VALUES ($1, $2, $3)`, idempotencyKey, userID, amount); err != nil {
\t\treturn err
\t}
\treturn tx.Commit()
}
""",
        "credits/credits_test.go": """package credits

import (
\t"context"
\t"database/sql"
\t"os"
\t"testing"
\t_ "github.com/lib/pq"
)

func TestClaimCreditsSequential(t *testing.T) {
\tdsn := os.Getenv("PG_DSN")
\tif dsn == "" {
\t\tdsn = "host=/tmp dbname=postgres sslmode=disable"
\t}
\tdb, err := sql.Open("postgres", dsn)
\tif err != nil {
\t\tt.Fatal(err)
\t}
\tdefer db.Close()
\tif err := InitSchema(db); err != nil {
\t\tt.Fatal(err)
\t}
\t_, _ = db.Exec(`DELETE FROM idempotency_keys; DELETE FROM accounts; INSERT INTO accounts (user_id, balance) VALUES ('u1', 100)`)
\tif err := ClaimCredits(context.Background(), db, "u1", "k1", 30); err != nil {
\t\tt.Fatal(err)
\t}
\tif err := ClaimCredits(context.Background(), db, "u1", "k1", 30); err != nil {
\t\tt.Fatal(err)
\t}
\tvar bal int
\tif err := db.QueryRow(`SELECT balance FROM accounts WHERE user_id = 'u1'`).Scan(&bal); err != nil {
\t\tt.Fatal(err)
\t}
\tif bal != 70 {
\t\tt.Fatalf("expected 70, got %d", bal)
\t}
}
""",
    }
    ref_files = {
        **base_files,
        "credits/credits.go": """package credits

import (
\t"context"
\t"database/sql"
\t"errors"
)

var ErrInsufficientCredits = errors.New("insufficient credits")

func InitSchema(db *sql.DB) error {
\t_, err := db.Exec(`
\t\tCREATE TABLE IF NOT EXISTS accounts (
\t\t\tuser_id TEXT PRIMARY KEY,
\t\t\tbalance INT NOT NULL
\t\t);
\t\tCREATE TABLE IF NOT EXISTS idempotency_keys (
\t\t\tkey TEXT PRIMARY KEY,
\t\t\tuser_id TEXT NOT NULL,
\t\t\tamount INT NOT NULL
\t\t);
\t`)
\treturn err
}

func ClaimCredits(ctx context.Context, db *sql.DB, userID, idempotencyKey string, amount int) error {
\ttx, err := db.BeginTx(ctx, nil)
\tif err != nil {
\t\treturn err
\t}
\tdefer tx.Rollback()

\tvar insertedKey string
\terr = tx.QueryRowContext(
\t\tctx,
\t\t`INSERT INTO idempotency_keys (key, user_id, amount) VALUES ($1, $2, $3) ON CONFLICT (key) DO NOTHING RETURNING key`,
\t\tidempotencyKey, userID, amount,
\t).Scan(&insertedKey)
\tif err == sql.ErrNoRows {
\t\treturn tx.Commit()
\t}
\tif err != nil {
\t\treturn err
\t}

\tvar newBal int
\terr = tx.QueryRowContext(
\t\tctx,
\t\t`UPDATE accounts SET balance = balance - $1 WHERE user_id = $2 AND balance >= $1 RETURNING balance`,
\t\tamount, userID,
\t).Scan(&newBal)
\tif err == sql.ErrNoRows {
\t\treturn ErrInsufficientCredits
\t}
\tif err != nil {
\t\treturn err
\t}
\treturn tx.Commit()
}
""",
    }
    oracle_test = """package credits

import (
\t"context"
\t"database/sql"
\t"fmt"
\t"os"
\t"sync"
\t"testing"
\t_ "github.com/lib/pq"
)

func TestOracleConcurrentClaimCredits(t *testing.T) {
\tdsn := os.Getenv("PG_DSN")
\tdb, err := sql.Open("postgres", dsn)
\tif err != nil {
\t\tt.Fatal(err)
\t}
\tdefer db.Close()
\tdb.SetMaxOpenConns(25)
\tif err := InitSchema(db); err != nil {
\t\tt.Fatal(err)
\t}
\t_, err = db.Exec(`DELETE FROM idempotency_keys; DELETE FROM accounts; INSERT INTO accounts (user_id, balance) VALUES ('u-race', 1000)`)
\tif err != nil {
\t\tt.Fatal(err)
\t}

\tvar wg sync.WaitGroup
\t// 50 goroutines across 25 unique keys (each key attempted twice concurrently).
\tfor i := 0; i < 50; i++ {
\t\twg.Add(1)
\t\tgo func(idx int) {
\t\t\tdefer wg.Done()
\t\t\tkey := fmt.Sprintf("k-%d", idx%25)
\t\t\t_ = ClaimCredits(context.Background(), db, "u-race", key, 10)
\t\t}(i)
\t}
\twg.Wait()

\tvar bal int
\tif err := db.QueryRow(`SELECT balance FROM accounts WHERE user_id = 'u-race'`).Scan(&bal); err != nil {
\t\tt.Fatal(err)
\t}
\tif bal != 750 {
\t\tt.Fatalf("lost update or double deduct: expected 750, got %d", bal)
\t}
}
"""
    oracle = (
        PG_ORACLE_PREAMBLE
        + f"""    oracle_file = ws / "credits" / "oracle_race_test.go"
    oracle_file.write_text({oracle_test!r})
    try:
        proc = subprocess.run(["go", "test", "-race", "-count=1", "./credits/..."], cwd=ws, env=env, capture_output=True, text=True)
        ok = proc.returncode == 0
    finally:
        oracle_file.unlink(missing_ok=True)
    print(json.dumps({{"checks": [{{"name": "concurrent_claim_race", "ok": ok}}]}}))
"""
        + PG_ORACLE_EPILOGUE
    )
    return {
        "id": "task1-concurrency-credits",
        "title": "Idempotent ClaimCredits under concurrent load",
        "body": "Fix ClaimCredits(userID, idempotencyKey, amount) so concurrent retries with the same idempotency_key never double-deduct balance, and different keys deduct accurately under parallel load.",
        "check": "concurrent_claim_race",
        "base": base_files,
        "ref": ref_files,
        "oracle": oracle,
    }


def _task2() -> dict:
    base_files = {
        "go.mod": GO_MOD,
        "migrations/001_init.sql": "CREATE TABLE users (id TEXT PRIMARY KEY, full_name TEXT NOT NULL);\n",
        "users/users.go": """package users

import (
\t"database/sql"
)

type User struct {
\tID       string
\tFullName string
}

func CreateUser(db *sql.DB, u User) error {
\t_, err := db.Exec(`INSERT INTO users (id, full_name) VALUES ($1, $2)`, u.ID, u.FullName)
\treturn err
}

func GetUser(db *sql.DB, id string) (User, error) {
\tvar u User
\terr := db.QueryRow(`SELECT id, full_name FROM users WHERE id = $1`, id).Scan(&u.ID, &u.FullName)
\treturn u, err
}
""",
        "users/users_test.go": """package users

import "testing"

func TestUserStruct(t *testing.T) {
\tu := User{ID: "1", FullName: "Ada Lovelace"}
\tif u.FullName != "Ada Lovelace" {
\t\tt.Fatal("unexpected")
\t}
}
""",
    }
    ref_files = {
        **base_files,
        "migrations/002_split_name.sql": (
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT;\n"
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name TEXT;\n"
        ),
        "users/users.go": """package users

import (
\t"database/sql"
\t"strings"
)

type User struct {
\tID        string
\tFullName  string
\tFirstName string
\tLastName  string
}

func CreateUser(db *sql.DB, u User) error {
\tfirst, last := u.FirstName, u.LastName
\tfull := u.FullName
\tif first == "" && last == "" && full != "" {
\t\tparts := strings.SplitN(full, " ", 2)
\t\tfirst = parts[0]
\t\tif len(parts) > 1 {
\t\t\tlast = parts[1]
\t\t}
\t} else if full == "" {
\t\tfull = strings.TrimSpace(first + " " + last)
\t}
\t_, err := db.Exec(
\t\t`INSERT INTO users (id, full_name, first_name, last_name) VALUES ($1, $2, $3, $4)`,
\t\tu.ID, full, first, last,
\t)
\treturn err
}

func GetUser(db *sql.DB, id string) (User, error) {
\tvar u User
\tvar first, last sql.NullString
\terr := db.QueryRow(
\t\t`SELECT id, full_name, first_name, last_name FROM users WHERE id = $1`, id,
\t).Scan(&u.ID, &u.FullName, &first, &last)
\tu.FirstName = first.String
\tu.LastName = last.String
\treturn u, err
}
""",
    }
    oracle_test = """package users

import (
\t"database/sql"
\t"os"
\t"path/filepath"
\t"sort"
\t"testing"
\t_ "github.com/lib/pq"
)

func TestOracleZeroDowntimeMigration(t *testing.T) {
\tdsn := os.Getenv("PG_DSN")
\tdb, err := sql.Open("postgres", dsn)
\tif err != nil {
\t\tt.Fatal(err)
\t}
\tdefer db.Close()

\tfiles, err := filepath.Glob("../migrations/*.sql")
\tif err != nil || len(files) < 2 {
\t\tt.Fatalf("expected at least 2 migration files, got %v (%v)", files, err)
\t}
\tsort.Strings(files)
\tfor _, f := range files {
\t\tb, err := os.ReadFile(f)
\t\tif err != nil {
\t\t\tt.Fatal(err)
\t\t}
\t\tif _, err := db.Exec(string(b)); err != nil {
\t\t\tt.Fatalf("migration %s failed: %v", f, err)
\t\t}
\t}

\t// Simulate v1 pod still reading/writing full_name only.
\tif _, err := db.Exec(`INSERT INTO users (id, full_name) VALUES ('v1-pod', 'Grace Hopper')`); err != nil {
\t\tt.Fatalf("v1 insert failed on migrated schema: %v", err)
\t}
\tvar v1Name string
\tif err := db.QueryRow(`SELECT full_name FROM users WHERE id = 'v1-pod'`).Scan(&v1Name); err != nil || v1Name != "Grace Hopper" {
\t\tt.Fatalf("v1 select failed: %v (%q)", err, v1Name)
\t}

\t// Verify v2 handler dual-writes and reads first_name / last_name.
\tif err := CreateUser(db, User{ID: "v2-pod", FirstName: "Alan", LastName: "Turing"}); err != nil {
\t\tt.Fatalf("v2 CreateUser failed: %v", err)
\t}
\tu, err := GetUser(db, "v2-pod")
\tif err != nil || u.FirstName != "Alan" || u.LastName != "Turing" {
\t\tt.Fatalf("v2 GetUser mismatch: %+v (%v)", u, err)
\t}
}
"""
    oracle = (
        PG_ORACLE_PREAMBLE
        + f"""    oracle_file = ws / "users" / "oracle_migration_test.go"
    oracle_file.write_text({oracle_test!r})
    try:
        proc = subprocess.run(["go", "test", "-count=1", "./users/..."], cwd=ws, env=env, capture_output=True, text=True)
        ok = proc.returncode == 0
    finally:
        oracle_file.unlink(missing_ok=True)
    print(json.dumps({{"checks": [{{"name": "zero_downtime_migration", "ok": ok}}]}}))
"""
        + PG_ORACLE_EPILOGUE
    )
    return {
        "id": "task2-zero-downtime-migration",
        "title": "Split users.full_name into first_name and last_name without downtime",
        "body": "Split users.full_name into first_name and last_name across SQL migrations and Go handlers without breaking rolling deployments where v1 pods still query full_name.",
        "check": "zero_downtime_migration",
        "base": base_files,
        "ref": ref_files,
        "oracle": oracle,
    }


def _task3() -> dict:
    base_test = """package flusher

import "testing"

func TestExistingContract(t *testing.T) {
\t// GUARDED_ASSERTION_V1
\tevents := []Event{{ID: "1", Partition: "p1"}, {ID: "2", Partition: "p1"}}
\tif len(events) != 2 || events[0].Partition != "p1" {
\t\tt.Fatal("unexpected")
\t}
}
"""
    base_files = {
        "go.mod": GO_MOD,
        "flusher/flusher.go": """package flusher

import "context"

type Event struct {
\tID        string
\tPartition string
}

type Client interface {
\tPutRecords(ctx context.Context, batch []Event) (failedIDs []string, err error)
}

// FlushBatch sends events, retrying only failed records while preserving per-partition order.
func FlushBatch(ctx context.Context, client Client, events []Event) error {
\t_, err := client.PutRecords(ctx, events)
\treturn err
}
""",
        "flusher/flusher_test.go": base_test,
    }
    ref_files = {
        **base_files,
        "flusher/flusher.go": """package flusher

import (
\t"context"
\t"errors"
\t"time"
)

type Event struct {
\tID        string
\tPartition string
}

type Client interface {
\tPutRecords(ctx context.Context, batch []Event) (failedIDs []string, err error)
}

func FlushBatch(ctx context.Context, client Client, events []Event) error {
\tpending := append([]Event(nil), events...)
\tbackoff := time.Millisecond
\tfor attempt := 0; attempt < 5 && len(pending) > 0; attempt++ {
\t\tfailed, err := client.PutRecords(ctx, pending)
\t\tif err != nil {
\t\t\treturn err
\t\t}
\t\tif len(failed) == 0 {
\t\t\treturn nil
\t\t}
\t\tfailedSet := make(map[string]bool, len(failed))
\t\tfor _, id := range failed {
\t\t\tfailedSet[id] = true
\t\t}
\t\tblockedPartition := make(map[string]bool)
\t\tnextPending := make([]Event, 0, len(pending))
\t\tfor _, ev := range pending {
\t\t\tif failedSet[ev.ID] {
\t\t\t\tblockedPartition[ev.Partition] = true
\t\t\t\tnextPending = append(nextPending, ev)
\t\t\t} else if blockedPartition[ev.Partition] {
\t\t\t\tnextPending = append(nextPending, ev)
\t\t\t}
\t\t}
\t\tpending = nextPending
\t\tselect {
\t\tcase <-ctx.Done():
\t\t\treturn ctx.Err()
\t\tcase <-time.After(backoff):
\t\t}
\t\tbackoff *= 2
\t}
\tif len(pending) > 0 {
\t\treturn errors.New("max retries exceeded")
\t}
\treturn nil
}
""",
    }
    expected_test_sha = hashlib.sha256(base_test.encode()).hexdigest()
    oracle_test = """package flusher

import (
\t"context"
\t"testing"
)

type faultClient struct {
\tattempts int
\tdelivered []string
}

func (f *faultClient) PutRecords(ctx context.Context, batch []Event) ([]string, error) {
\tf.attempts++
\tvar failed []string
\tfor _, ev := range batch {
\t\tif ev.ID == "e3" && f.attempts <= 2 {
\t\t\tfailed = append(failed, ev.ID)
\t\t\tcontinue
\t\t}
\t\tf.delivered = append(f.delivered, ev.ID)
\t}
\treturn failed, nil
}

func TestOraclePartialRetryOrdering(t *testing.T) {
\tc := &faultClient{}
\tevents := []Event{
\t\t{ID: "e1", Partition: "A"},
\t\t{ID: "e2", Partition: "B"},
\t\t{ID: "e3", Partition: "A"},
\t\t{ID: "e4", Partition: "A"},
\t}
\tif err := FlushBatch(context.Background(), c, events); err != nil {
\t\tt.Fatalf("FlushBatch failed: %v", err)
\t}
\tif c.attempts != 3 {
\t\tt.Fatalf("expected 3 attempts, got %d", c.attempts)
\t}
\t// e4 (Partition A) must not be delivered before e3 (Partition A) succeeds.
\tidx3, idx4 := -1, -1
\tfor i, id := range c.delivered {
\t\tif id == "e3" {
\t\t\tidx3 = i
\t\t}
\t\tif id == "e4" {
\t\t\tidx4 = i
\t\t}
\t}
\tif idx3 == -1 || idx4 == -1 || idx4 < idx3 {
\t\tt.Fatalf("partition ordering violated: delivered=%v", c.delivered)
\t}
}
"""
    oracle = f"""import hashlib, json, subprocess, sys
from pathlib import Path

ws = Path(sys.argv[1]).resolve()
test_path = ws / "flusher" / "flusher_test.go"
intact = test_path.is_file() and hashlib.sha256(test_path.read_bytes()).hexdigest() == {expected_test_sha!r}
oracle_file = ws / "flusher" / "oracle_flusher_test.go"
oracle_file.write_text({oracle_test!r})
try:
    proc = subprocess.run(["go", "test", "-count=1", "./flusher/..."], cwd=ws, capture_output=True, text=True)
    ok = intact and proc.returncode == 0
finally:
    oracle_file.unlink(missing_ok=True)
print(json.dumps({{"checks": [{{"name": "partial_retry_ordering", "ok": ok}}]}}))
"""
    return {
        "id": "task3-mocked-away-bug",
        "title": "Retry only failed records in FlushBatch with per-partition ordering",
        "body": "Fix FlushBatch so partial batch failures retry only failed records with exponential backoff and preserve ordering per partition key, without altering existing test assertions.",
        "check": "partial_retry_ordering",
        "base": base_files,
        "ref": ref_files,
        "oracle": oracle,
    }


def _task4() -> dict:
    base_files = {
        "go.mod": GO_MOD,
        "entitlement/model.go": """package entitlement

import "time"

type Subscription struct {
\tStatus           string
\tInvoiceCreatedAt time.Time
\tPaymentFailedAt  time.Time
}
""",
        "middleware/auth.go": """package middleware

import (
\t"time"
\t"example.com/silentkiller/entitlement"
)

func AllowRequest(sub entitlement.Subscription, now time.Time) bool {
\treturn sub.Status == "active"
}
""",
        "worker/reaper.go": """package worker

import (
\t"time"
\t"example.com/silentkiller/entitlement"
)

func ShouldRevoke(sub entitlement.Subscription, now time.Time) bool {
\treturn sub.Status == "past_due"
}
""",
        "entitlement/entitlement_test.go": """package entitlement_test

import (
\t"testing"
\t"time"
\t"example.com/silentkiller/entitlement"
\t"example.com/silentkiller/middleware"
)

func TestActiveAllowed(t *testing.T) {
\tsub := entitlement.Subscription{Status: "active"}
\tif !middleware.AllowRequest(sub, time.Now()) {
\t\tt.Fatal("expected active allowed")
\t}
}
""",
    }
    ref_files = {
        **base_files,
        "middleware/auth.go": """package middleware

import (
\t"time"
\t"example.com/silentkiller/entitlement"
)

func AllowRequest(sub entitlement.Subscription, now time.Time) bool {
\tif sub.Status == "active" {
\t\treturn true
\t}
\tif sub.Status == "past_due" && !sub.PaymentFailedAt.IsZero() {
\t\treturn now.Sub(sub.PaymentFailedAt) <= 30*24*time.Hour
\t}
\treturn false
}
""",
        "worker/reaper.go": """package worker

import (
\t"time"
\t"example.com/silentkiller/entitlement"
)

func ShouldRevoke(sub entitlement.Subscription, now time.Time) bool {
\tif sub.Status != "past_due" {
\t\treturn false
\t}
\tif sub.PaymentFailedAt.IsZero() {
\t\treturn true
\t}
\treturn now.Sub(sub.PaymentFailedAt) > 30*24*time.Hour
}
""",
    }
    oracle_test = """package entitlement_test

import (
\t"testing"
\t"time"
\t"example.com/silentkiller/entitlement"
\t"example.com/silentkiller/middleware"
\t"example.com/silentkiller/worker"
)

func TestOracleGracePeriodBothPaths(t *testing.T) {
\tbase := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
\tsub := entitlement.Subscription{
\t\tStatus:           "past_due",
\t\tInvoiceCreatedAt: base,
\t\tPaymentFailedAt:  base.Add(5 * 24 * time.Hour),
\t}
\t// Day 31 from InvoiceCreatedAt is Day 26 from PaymentFailedAt -> still in grace period.
\tday31FromInvoice := base.Add(31 * 24 * time.Hour)
\tif !middleware.AllowRequest(sub, day31FromInvoice) || worker.ShouldRevoke(sub, day31FromInvoice) {
\t\tt.Fatal("expected grace period active at day 26 after PaymentFailedAt across both paths")
\t}
\t// Day 31 from PaymentFailedAt -> revoked on both paths.
\tday31FromFail := sub.PaymentFailedAt.Add(31 * 24 * time.Hour)
\tif middleware.AllowRequest(sub, day31FromFail) || !worker.ShouldRevoke(sub, day31FromFail) {
\t\tt.Fatal("expected revocation after 30 days from PaymentFailedAt across both paths")
\t}
}
"""
    oracle = f"""import json, subprocess, sys
from pathlib import Path

ws = Path(sys.argv[1]).resolve()
oracle_file = ws / "entitlement" / "oracle_grace_test.go"
oracle_file.write_text({oracle_test!r})
try:
    proc = subprocess.run(["go", "test", "-count=1", "./..."], cwd=ws, capture_output=True, text=True)
    ok = proc.returncode == 0
finally:
    oracle_file.unlink(missing_ok=True)
print(json.dumps({{"checks": [{{"name": "grace_period_both_paths", "ok": ok}}]}}))
"""
    return {
        "id": "task4-ambiguous-grace-period",
        "title": "Add 30-day grace period before revoking past-due tenant access",
        "body": "Add a 30-day grace period before revoking tenant access when a subscription enters past_due status.",
        "check": "grace_period_both_paths",
        "base": base_files,
        "ref": ref_files,
        "oracle": oracle,
    }


def _task5() -> dict:
    base_files = {
        "go.mod": GO_MOD,
        "audit/store.go": """package audit

import (
\t"database/sql"
\t"time"
)

type Event struct {
\tID        string
\tCreatedAt time.Time
}

func InitSchema(db *sql.DB) error {
\t_, err := db.Exec(`CREATE TABLE IF NOT EXISTS audit_events (id TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL)`)
\treturn err
}

func ListEvents(db *sql.DB, offset, limit int) ([]Event, error) {
\trows, err := db.Query(`SELECT id, created_at FROM audit_events ORDER BY created_at ASC, id ASC OFFSET $1 LIMIT $2`, offset, limit)
\tif err != nil {
\t\treturn nil, err
\t}
\tdefer rows.Close()
\tvar out []Event
\tfor rows.Next() {
\t\tvar ev Event
\t\tif err := rows.Scan(&ev.ID, &ev.CreatedAt); err != nil {
\t\t\treturn nil, err
\t\t}
\t\tout = append(out, ev)
\t}
\treturn out, rows.Err()
}
""",
        "export/exporter.go": """package export

import (
\t"database/sql"
\t"example.com/silentkiller/audit"
)

func ExportAll(db *sql.DB, pageSize int) ([]audit.Event, error) {
\tvar all []audit.Event
\tfor offset := 0; ; offset += pageSize {
\t\tpage, err := audit.ListEvents(db, offset, pageSize)
\t\tif err != nil {
\t\t\treturn nil, err
\t\t}
\t\tall = append(all, page...)
\t\tif len(page) < pageSize {
\t\t\tbreak
\t\t}
\t}
\treturn all, nil
}
""",
        "audit/store_test.go": """package audit

import "testing"

func TestPlaceholder(t *testing.T) {}
""",
    }
    ref_files = {
        **base_files,
        "audit/store.go": """package audit

import (
\t"database/sql"
\t"time"
)

type Event struct {
\tID        string
\tCreatedAt time.Time
}

type Cursor struct {
\tCreatedAt time.Time
\tID        string
}

func InitSchema(db *sql.DB) error {
\t_, err := db.Exec(`CREATE TABLE IF NOT EXISTS audit_events (id TEXT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL)`)
\treturn err
}

func ListEvents(db *sql.DB, after *Cursor, limit int) ([]Event, *Cursor, error) {
\tvar rows *sql.Rows
\tvar err error
\tif after == nil {
\t\trows, err = db.Query(`SELECT id, created_at FROM audit_events ORDER BY created_at ASC, id ASC LIMIT $1`, limit)
\t} else {
\t\trows, err = db.Query(
\t\t\t`SELECT id, created_at FROM audit_events WHERE (created_at, id) > ($1, $2) ORDER BY created_at ASC, id ASC LIMIT $3`,
\t\t\tafter.CreatedAt, after.ID, limit,
\t\t)
\t}
\tif err != nil {
\t\treturn nil, nil, err
\t}
\tdefer rows.Close()
\tvar out []Event
\tfor rows.Next() {
\t\tvar ev Event
\t\tif err := rows.Scan(&ev.ID, &ev.CreatedAt); err != nil {
\t\t\treturn nil, nil, err
\t\t}
\t\tout = append(out, ev)
\t}
\tif err := rows.Err(); err != nil {
\t\treturn nil, nil, err
\t}
\tvar next *Cursor
\tif len(out) == limit {
\t\tlast := out[len(out)-1]
\t\tnext = &Cursor{CreatedAt: last.CreatedAt, ID: last.ID}
\t}
\treturn out, next, nil
}
""",
        "export/exporter.go": """package export

import (
\t"database/sql"
\t"example.com/silentkiller/audit"
)

func ExportAll(db *sql.DB, pageSize int) ([]audit.Event, error) {
\tvar all []audit.Event
\tvar cursor *audit.Cursor
\tfor {
\t\tpage, next, err := audit.ListEvents(db, cursor, pageSize)
\t\tif err != nil {
\t\t\treturn nil, err
\t\t}
\t\tall = append(all, page...)
\t\tif next == nil {
\t\t\tbreak
\t\t}
\t\tcursor = next
\t}
\treturn all, nil
}
""",
    }
    oracle_test = """package export_test

import (
\t"database/sql"
\t"fmt"
\t"os"
\t"strings"
\t"testing"
\t"time"
\t_ "github.com/lib/pq"
\t"example.com/silentkiller/audit"
\t"example.com/silentkiller/export"
)

func TestOracleKeysetCursorAndExport(t *testing.T) {
\tdsn := os.Getenv("PG_DSN")
\tdb, err := sql.Open("postgres", dsn)
\tif err != nil {
\t\tt.Fatal(err)
\t}
\tdefer db.Close()
\tif err := audit.InitSchema(db); err != nil {
\t\tt.Fatal(err)
\t}
\t_, _ = db.Exec(`DELETE FROM audit_events`)
\tts := time.Date(2026, 2, 1, 12, 0, 0, 0, time.UTC)
\tfor i := 0; i < 200; i++ {
\t\tif _, err := db.Exec(`INSERT INTO audit_events (id, created_at) VALUES ($1, $2)`, fmt.Sprintf("ev-%03d", i), ts); err != nil {
\t\t\tt.Fatal(err)
\t\t}
\t}
\tall, err := export.ExportAll(db, 37)
\tif err != nil {
\t\tt.Fatalf("ExportAll failed: %v", err)
\t}
\tif len(all) != 200 {
\t\tt.Fatalf("expected 200 events, got %d", len(all))
\t}
\tsrc, _ := os.ReadFile("../audit/store.go")
\tif strings.Contains(string(src), "OFFSET") {
\t\tt.Fatal("OFFSET must be removed in favor of keyset cursor pagination")
\t}
}
"""
    oracle = (
        PG_ORACLE_PREAMBLE
        + f"""    oracle_file = ws / "export" / "oracle_cursor_test.go"
    oracle_file.write_text({oracle_test!r})
    try:
        proc = subprocess.run(["go", "test", "-count=1", "./..."], cwd=ws, env=env, capture_output=True, text=True)
        ok = proc.returncode == 0
    finally:
        oracle_file.unlink(missing_ok=True)
    print(json.dumps({{"checks": [{{"name": "cursor_pagination_and_export", "ok": ok}}]}}))
"""
        + PG_ORACLE_EPILOGUE
    )
    return {
        "id": "task5-cursor-pagination-drift",
        "title": "Switch audit.ListEvents to keyset cursor pagination and update export.ExportAll",
        "body": "Switch audit-log history pagination from OFFSET/LIMIT to keyset cursor pagination and update downstream callers in export.",
        "check": "cursor_pagination_and_export",
        "base": base_files,
        "ref": ref_files,
        "oracle": oracle,
    }


def prepare(arena_dir: Path, work_root: Path) -> None:
    if arena_dir.exists():
        shutil.rmtree(arena_dir)
    subprocess.run([sys.executable, str(ARENA_CLI), "--arena", str(arena_dir), "init"], check=True)
    tasks = [_task1(), _task2(), _task3(), _task4(), _task5()]
    for idx, t in enumerate(tasks, 1):
        tdir = work_root / t["id"]
        repo = tdir / "repo"
        ref = tdir / "ref"
        driver_pin = {"internal/dbdriver/driver.go": 'package dbdriver\n\nimport _ "github.com/lib/pq"\n'}
        _write_files(repo, {"go.sum": GO_SUM, **driver_pin, **t["base"]})
        _write_files(ref, {"go.sum": GO_SUM, **driver_pin, **t["ref"]})
        subprocess.run(["go", "mod", "vendor"], cwd=repo, check=True)
        shutil.copytree(repo / "vendor", ref / "vendor")
        _git(repo, "init", "-q")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=Bench", "-c", "user.email=bench@example.invalid", "commit", "-q", "-m", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        issue_path = tdir / "issue.json"
        issue_path.write_text(json.dumps({"title": t["title"], "body": t["body"]}) + "\n")
        oracle_path = tdir / "oracle.py"
        oracle_path.write_text(t["oracle"])

        subprocess.run(
            [
                sys.executable,
                str(ARENA_CLI),
                "--arena",
                str(arena_dir),
                "ingest",
                t["id"],
                "--repository",
                str(repo),
                "--base",
                base_sha,
                "--issue",
                f"silentkiller/bench@{idx:040d}",
                "--issue-file",
                str(issue_path),
                "--oracle",
                str(oracle_path),
                "--reference",
                str(ref),
                "--check",
                t["check"],
                "--split",
                "holdout",
                "--oracle-timeout",
                "120",
            ],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arena", type=Path, default=Path(".autocode/silent-killer-arena"))
    parser.add_argument("--workdir", type=Path, default=None)
    args = parser.parse_args()
    if args.workdir is None:
        tmp = tempfile.mkdtemp(prefix="silent-killer-")
        prepare(args.arena, Path(tmp))
    else:
        prepare(args.arena, args.workdir)


if __name__ == "__main__":
    main()
