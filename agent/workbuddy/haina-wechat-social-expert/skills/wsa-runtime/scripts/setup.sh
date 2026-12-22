#!/bin/bash
set -eu
case "${1:-}" in
  --probe) operation=probe ;;
  --initialize|--upgrade-copy) operation="${1#--}" ;;
  *) exit 2 ;;
esac
shift
exec /bin/bash "$(dirname "$0")/run.sh" "$operation" "$@"
