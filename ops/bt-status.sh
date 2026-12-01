#!/bin/bash
# Live status of the news backtest. Run anytime: ops/bt-status.sh
# DEAD PATH REPAIRED (2026-09-29). This pointed at a session-scoped temp dir
# (…/tasks/b53is4q4w.output) that has long since been reaped, so every run
# silently reported "collecting news windows…" forever. The backtest harness it
# watched (bt_news.py) is ALSO gone — it lived in that same temp dir — so the
# 2022 exit-geometry study is currently unreproducible. Point ITB_BT_OUT at a
# run's output to use this again.
OUT="${ITB_BT_OUT:-}"
if [ -z "$OUT" ] || [ ! -f "$OUT" ]; then
  echo "bt-status: no backtest output to watch."
  echo "  The harness (bt_news.py) was never committed — it ran from a session"
  echo "  temp dir that has been reaped, so the 2022 study cannot be re-run."
  echo "  Set ITB_BT_OUT=/path/to/run.output once a harness exists again."
  exit 0
fi
API=/path/to/green-book/paper-trade-backend/paper-trade-api

total=$(grep -oE 'unique_items=[0-9]+' "$OUT" 2>/dev/null | tail -1 | cut -d= -f2)
done_n=$(grep -oE 'judged [0-9]+/' "$OUT" 2>/dev/null | tail -1 | tr -d 'judged /')
spent=$("$API/.venv/bin/python" -c "
import asyncio,logging,structlog
structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
from app.services import llm
async def g():
    s=await llm.get_status(); print(f\"{s['spentInr']:.2f}/{s['budgetInr']:.0f}\")
asyncio.run(g())" 2>/dev/null | tail -1)

if pgrep -f bt_news.py >/dev/null; then state="RUNNING"; else state="FINISHED"; fi
: "${total:=?}"; : "${done_n:=0}"

if [ "$total" != "?" ] && [ "$total" -gt 0 ] 2>/dev/null; then
  pct=$(( done_n * 100 / total ))
  filled=$(( pct * 30 / 100 ))
  bar=$(printf '%*s' "$filled" '' | tr ' ' '#')$(printf '%*s' $(( 30 - filled )) '' | tr ' ' '.')
  printf "  [%s] %3d%%  %s/%s items\n" "$bar" "$pct" "$done_n" "$total"
else
  printf "  [%s]  collecting news windows...\n" "$(printf '%*s' 30 '' | tr ' ' '.')"
fi
printf "  state: %-9s  LLM budget: Rs %s\n" "$state" "${spent:-?}"

if [ "$state" = "FINISHED" ]; then
  echo "  --- result ---"
  sed -n '/RESULT/,$p' "$OUT" 2>/dev/null | sed 's/^/  /'
fi
