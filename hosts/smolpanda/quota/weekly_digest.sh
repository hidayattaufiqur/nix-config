#!/usr/bin/env bash
set -uo pipefail
# Weekly Nine Dots work-hours report: PNG card + the existing text detail.
#
# The card is rendered from weekly_card.py's JSON, which runs the SAME ODS query
# as weekly_work_report_ods.py, so the image and the text below it cannot disagree.
#
# Three cron traps, all silent:
#   * PATH=/usr/bin:/bin -> no python3, no docker, no mkdir. Everything absolute.
#   * MEDIA: paths under /var/lib are denied by the gateway media validator even
#     though that is the Hermes home here. Only cache/{images,audio,videos,
#     documents,screenshots} are accepted, so the card lands in cache/images.
#   * render_report.py has no `weekly` kind until 2026-12-04; the call below ran
#     for weeks, exit 0, and produced nothing. The kind now exists and is an
#     alias of `timesheet`, so the failure mode is gone at the source.
# render_report.py echoes its output path; that goes to /dev/null so stdout stays
# clean apart from the MEDIA: line and the report body.
PY=/run/current-system/sw/bin/python3
[ -x "$PY" ] || PY=$(command -v python3 2>/dev/null)
[ -z "$PY" ] && { echo "no python3" >&2; exit 0; }

SCRIPTS=/var/lib/hermes/.hermes/scripts
OUTDIR=/var/lib/hermes/.hermes/cache/images
[ -d "$OUTDIR" ] || mkdir -p "$OUTDIR" 2>/dev/null || true
JSON=$OUTDIR/.weekly-latest.json
OUT=$OUTDIR/weekly-hours.png

# Card first: collect then render. A render failure falls through to text-only,
# which is exactly the pre-card behaviour, so a broken render never goes silent.
if "$PY" "$SCRIPTS/weekly_card.py" --json "$JSON" >/dev/null 2>&1; then
  "$PY" "$SCRIPTS/render_report.py" weekly "$OUT" --json "$JSON" >/dev/null 2>&1
  [ -s "$OUT" ] && echo "MEDIA:$OUT"
fi

# Full detail stays in the message: the card shows totals and per-day load, the
# text keeps the per-task breakdown that the image does not carry.
"$PY" "$SCRIPTS/weekly_work_report_ods.py"
