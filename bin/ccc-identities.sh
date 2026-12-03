ccc-run() {
  if [[ -z "$1" ]]; then
    echo "usage: ccc-run <name> [extra docker args...] [-- command...]" >&2
    return 1
  fi
  local name="$1"; shift
  # Args after "--" replace the default command (claude), e.g. `-- omni whoami`.
  local -a docker_args cmd_args
  local sep=${@[(i)--]}
  docker_args=("${@[1,sep-1]}")
  (( sep <= $# )) && cmd_args=("${@[sep+1,-1]}")
  # A per-identity setup script, if present, runs at every launch (see ccc-entrypoint).
  local setup="${functions_source[ccc-run]:A:h:h}/setup/$name.sh"
  [[ -f "$setup" ]] && docker_args=(-v "$setup:/ccc/setup.sh:ro" "${docker_args[@]}")
  local -a resource_args
  local arg has_memory_arg=0 has_cpus_arg=0
  for arg in "${docker_args[@]}"; do
    case "$arg" in
      --memory|--memory=*|-m|-m*) has_memory_arg=1 ;;
      --cpus|--cpus=*) has_cpus_arg=1 ;;
    esac
  done
  [[ "$has_memory_arg" == 0 ]] && resource_args+=(--memory "${CCC_MEMORY:-4g}")
  [[ "$has_cpus_arg" == 0 ]] && resource_args+=(--cpus "${CCC_CPUS:-2}")
  local repo_root="${functions_source[ccc-run]:A:h:h}"
  case "$PWD" in
    "$HOME"|/) echo "ccc-run: refusing to mount $PWD — cd into a project dir first" >&2; return 1 ;;
    "$repo_root") echo "ccc-run: refusing to mount the capsule repo ($PWD) — cd into a project dir first" >&2; return 1 ;;
  esac
  # Mount the launch directory at /<its basename> (and start there) so the path
  # inside the capsule mirrors the folder you came from, e.g. ~/proj/folder_a -> /folder_a.
  local mount="/${PWD:t}"
  docker run -it --rm \
    --cap-drop=ALL \
    --security-opt=no-new-privileges \
    --pids-limit=512 \
    "${resource_args[@]}" \
    -v "$(pwd):$mount" \
    -w "$mount" \
    -v "ccc-${name}-config:/home/node/.claude" \
    "${docker_args[@]}" \
    ccc "${cmd_args[@]}"
}

# Build (or rebuild) the image, then sweep the now-dangling previous image and
# stale build cache so rebuilds don't pile up untagged layers. Finds the repo
# root from this file's own location, so it works from any directory.
ccc-build() {
  local self="${functions_source[ccc-build]}"
  docker build -t ccc "${self:A:h:h}" "$@" && docker image prune -f && docker builder prune -f
}

_ccc_identities_dir="${${(%):-%x}:A:h}"
_ccc_github_helper="$_ccc_identities_dir/capsule-github"

# Resolve the helper when sourced, before the user changes directories.
capsule-github() {
  command "$_ccc_github_helper" "$@"
}

# Experimental auto mode (ccc-run-auto, ccc-auto-apply).
source "$_ccc_identities_dir/ccc-auto.sh"

# Real per-identity wrappers live in an untracked file next to this one.
[[ -f "$_ccc_identities_dir/ccc-identities.local.sh" ]] && \
  source "$_ccc_identities_dir/ccc-identities.local.sh"
unset _ccc_identities_dir
