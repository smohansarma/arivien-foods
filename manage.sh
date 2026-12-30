#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
project=arivien-foods
if [[ ${ARIVIEN_RELEASE_TEST:-0} == 1 ]]; then
  project=arivien-foods-release
  export ARIVIEN_NET=10.244.192
fi
export COMPOSE_PROJECT_NAME="$project" COMPOSE_PARALLEL_LIMIT=2
unset COMPOSE_PROFILES COMPOSE_FILE
mkdir -p .local
dc(){ docker compose -p "$project" -f compose.yaml "$@"; }
full(){ dc --profile mail "$@"; }
waitup(){ dc up --wait --wait-timeout 1200 "$@"; }
py(){
  if python3 -c 'import requests' 2>/dev/null; then python3 "$@"
  else
    if [[ ! -x .local/env/bin/python ]]; then python3 -m venv .local/env; fi
    .local/env/bin/python -c 'import requests' 2>/dev/null || .local/env/bin/python -m pip install -r requirements.txt
    .local/env/bin/python "$@"
  fi
}
init(){
  case "$1" in
  twenty)
    waitup tw-server
    py twenty.py ;;
  inventory)
    if [[ ! -s .local/runtime/inventory ]]; then
      dc run --rm --no-deps stock sh -ec 'cd src/backend/InvenTree && python3 manage.py migrate --noinput && python3 manage.py collectstatic --noinput'
      waitup stock
      py bootstrap.py stock
    fi
    waitup proxy
    if [[ ! -e .local/seeded ]]; then py seed.py; touch .local/seeded; fi ;;
  chat)
    waitup cw-postgres cw-redis
    if [[ ! -s .local/runtime/chat.json ]]; then
      dc run --rm --no-deps cw-rails bundle exec rails db:chatwoot_prepare
      waitup cw-rails
      py bootstrap.py chat
    fi ;;
  invoice)
    waitup in-web
    if [[ ! -s .local/runtime/invoice ]]; then py bootstrap.py invoice; fi ;;
  automation)
    waitup activepieces
    py bootstrap.py ap
    py flow.py ;;
  *) exit 2 ;;
  esac
}
start(){
  if [[ ${1:-} == --mail ]]; then full up --wait tw-mailpit cw-mailpit in-mailpit; fi
  for step in twenty inventory chat invoice automation; do echo "Starting $step"; init "$step"; done
  waitup
  dc exec -T orders python -B -c 'import app; assert len(app.balance())==25;app.api(app.cw+"/inboxes");app.api(app.inv+"clients?per_page=1");app.gql("{people(first:1){edges{node{id}}}}");app.api(app.ap+"flags")'
  py samples.py
  echo 'Kitchen http://localhost:18040 | Activepieces :18096 | Twenty :13000 | Chatwoot :13001 | Invoice Ninja :13002 | InvenTree http://127.0.0.1:13003'
  echo 'Local credentials are in .local/*-password. See README.md for usernames.'
}
op=$1;shift
if [[ $op != monitor && $op != status ]];then
 exec 9>.local/lock
 flock -n 9 || { echo 'Another command is running';exit 1; }
fi
if [[ ! -e .local/ap.env || $op == start || $op == restart || $op == component ]];then python3 configure.py; fi
full config -q
case "$op" in
 start) start "$@";;
 stop) full stop;;
 restart) full stop;start "$@";;
 status) full ps -a;;
 monitor) mapfile -t ids < <(full ps -q --status running); if ((${#ids[@]}));then docker stats "${ids[@]}" "$@";else echo 'Stopped';fi;;
 component) init "$1";;
 seed) py qa/generate_data.py;;
 test)
  py qa/generate_data.py
  py qa/baseline.py
  py qa/run_qa.py --stage "${1:-smoke}" --replenish --stop-on-fail
  if [[ ${1:-} == all ]];then py qa/reconcile.py;py qa/concurrency_bench.py;py qa/summary.py;fi ;;
 *) exit 2;;
esac
