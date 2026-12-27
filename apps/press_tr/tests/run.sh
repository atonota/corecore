#!/bin/sh
set -eu

# Run from the repository root against a disposable Press Compose project.
project="${PRESS_TEST_COMPOSE_PROJECT:?Set the disposable Press Compose project name}"
export PRESS_TEST_PANEL_URL="${PRESS_TEST_PANEL_URL:?Set platform_panel_url for the test site}"
export PRESS_TEST_PORT="${PRESS_TEST_PORT:-3363}"
export PRESS_TEST_MEASURE_ANONYMIZATION="${PRESS_TEST_MEASURE_ANONYMIZATION:-0}"
case "${FS_COLIMA_PROFILE:-factory}" in
	factory) press_context=colima-factory ;;
	default) press_context=colima ;;
	*) printf '%s\n' 'FS_COLIMA_PROFILE must be factory or default.' >&2; exit 2 ;;
esac
container="$(docker --context "$press_context" ps -q \
    --filter "label=com.docker.compose.project=$project" \
    --filter "label=com.docker.compose.service=web" \
    --filter "label=com.docker.compose.oneoff=False")"
if [ -z "$container" ] || [ "$(printf '%s\n' "$container" | wc -l)" -ne 1 ]; then
    printf 'Expected exactly one running web service in Compose project %s.\n' "$project" >&2
    exit 2
fi
repo_app=apps/press_tr
container_app=/home/frappe/benches/source/press_tr

python3.14 -B -m unittest discover -s dev/press

docker --context "$press_context" cp "$repo_app/press_tr/." "$container:$container_app/press_tr/"
docker --context "$press_context" cp "$repo_app/tests/." "$container:$container_app/tests/"
docker --context "$press_context" cp contracts/press_tr.openapi.yaml "$container:$container_app/tests/"
# CC-P184 reads Press with the identity-sync client and compares with its reconcile code.
docker --context "$press_context" cp identity/identity_sync/identity_sync "$container:$container_app/tests/"
docker --context "$press_context" exec -i -e PRESS_TEST_PORT -e PRESS_TEST_PANEL_URL \
    -e PRESS_TEST_MEASURE_ANONYMIZATION "$container" bash -s <<'BENCH'
set -eu
bench_root=/home/frappe/benches/frappe-bench
tests=/home/frappe/benches/source/press_tr/tests
baseline="$(mktemp /dev/shm/press-core.XXXXXX)"
trap 'rm -f "$baseline"' EXIT
"$bench_root/env/bin/python" -B "$tests/press_core_guard.py" "$bench_root/apps/press" > "$baseline"

set +e
(
set -euo pipefail
cd "$bench_root/sites"
"$bench_root/env/bin/python" - <<'PY'
import frappe

frappe.init("press.localhost")
frappe.connect()
email = "desk-user@example.test"
if not frappe.db.exists("User", email):
    user = frappe.get_doc({
        "doctype": "User",
        "email": email,
        "first_name": "Desk test",
        "send_welcome_email": 0,
        "roles": [{"role": "System Manager"}],
    })
    user.insert(ignore_permissions=True)
assert frappe.db.get_value("User", email, "user_type") == "System User"
# The run copies app files without a migrate. The trial request table is new (G-79).
frappe.reload_doc("press_identity", "doctype", "ptr_trial_signup", force=True)
frappe.reload_doc("press_billing", "doctype", "ptr_bank_transfer", force=True)
frappe.reload_doc("press_billing", "doctype", "ptr_iyzico_payment_record", force=True)
frappe.reload_doc("press_billing", "doctype", "ptr_iyzico_refund", force=True)
frappe.reload_doc("press_billing", "doctype", "ptr_withholding_certificate", force=True)
frappe.db.commit()
PY

fixture_state="$(mktemp /dev/shm/press-deletion-fixture.XXXXXX)"
fixture_script=/home/frappe/benches/source/press_tr/tests/deletion_fixture.py
test_server=
cleanup() {
    if [ -n "$test_server" ]; then
        kill "$test_server" 2>/dev/null || true
        wait "$test_server" 2>/dev/null || true
    fi
    "$bench_root/env/bin/python" "$fixture_script" restore "$fixture_state"
}
trap cleanup EXIT
"$bench_root/env/bin/python" "$fixture_script" setup "$fixture_state"

"$bench_root/env/bin/python" -m frappe.utils.bench_helper frappe serve \
    --port "$PRESS_TEST_PORT" --noreload > "$bench_root/logs/press-tr-tests.log" 2>&1 &
test_server=$!
ready=
for _ in {1..40}; do
    if curl -fs -H 'Host: press.localhost' \
        "http://127.0.0.1:$PRESS_TEST_PORT/api/method/ping" >/dev/null; then
        ready=yes
        break
    fi
    sleep 0.25
done
if [ "$ready" != yes ]; then
    tail -20 "$bench_root/logs/press-tr-tests.log" >&2
    exit 1
fi

export PANE_PORT="$((PRESS_TEST_PORT - 3))"
if [ "$PRESS_TEST_MEASURE_ANONYMIZATION" = 1 ]; then
    "$bench_root/env/bin/python" -B "$tests/measure_anonymization.py"
else
    "$bench_root/env/bin/python" -B -m unittest discover -s "$tests"
fi
)
test_status=$?
set -e
"$bench_root/env/bin/python" -B "$tests/press_core_guard.py" "$bench_root/apps/press" "$baseline"
exit "$test_status"
BENCH
