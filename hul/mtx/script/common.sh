# Shared part of nimo.sh and dwg.sh: find the file, read the board address, and run mtxctl.py write KIND.
# usage (from a script): write_param KIND "$@"     KIND = nimo | register
# A bare file name is looked up in hul/mtx/param/, then hul/mtx/param/v2/.
# The board address is HUL_MTX_IP, or HUL_MTX_IP=... in script/board.env (ignored by Git, never commit it).
# The report goes to $HUL_MTX_EVIDENCE_DIR (default: hul/mtx/evidence) in a new directory named by time and file.
mtx=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

write_param() {
  local kind=$1; shift
  local yes=() args=() a file out
  for a in "$@"; do case $a in --yes) yes=(--yes);; -h|--help) usage; exit 0;; *) args+=("$a");; esac; done
  [ ${#args[@]} -eq 1 ] || { usage; exit 2; }
  file=${args[0]}
  [ -f "$file" ] || file=$mtx/param/${args[0]}
  [ -f "$file" ] || file=$mtx/param/v2/${args[0]}
  [ -f "$file" ] || { echo "no such file: ${args[0]}" >&2; exit 1; }
  if [ -z "${HUL_MTX_IP:-}" ] && [ -f "$mtx/script/board.env" ]; then
    HUL_MTX_IP=$(sed -n 's/^HUL_MTX_IP=//p' "$mtx/script/board.env" | tail -1)
  fi
  : "${HUL_MTX_IP:?set HUL_MTX_IP or write HUL_MTX_IP=... in $mtx/script/board.env}"
  grep -v '^#' "$file" | grep -v '^[[:space:]]*$'
  [ "$kind" = nimo ] && grep -Eq '^OUT[1-4][[:space:]]+0[[:space:]]*$' "$file" &&
    echo "note: Trig3D (0) is selected; it fires only if a 3D matrix is loaded (param/v2/matrix3d_off.txt is all zero)"
  out=${HUL_MTX_EVIDENCE_DIR:-$mtx/evidence}/$(date +%Y%m%d-%H%M%S)-$(basename "$file" .txt)
  mkdir -p "$(dirname "$out")"
  exec python3 "$mtx/mtxctl.py" write "$kind" "$file" --ip "$HUL_MTX_IP" --out "$out" "${yes[@]}"
}
