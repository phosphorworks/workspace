# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
# shellcheck shell=bash
#
# Sourced before each ccache run of the Nix CI (default.nix), with the
# compiler's arguments in "$@" and the C++ compiler in $NIX_CI_CXX. It does three
# things.
#
# 1. A fixed path for the pinned libraries. The path of a pinned Phosphor
#    library has the commit in its name, so it changes with every pin, also when
#    no file changes, and ccache hashes the path of each header. The library is
#    in the store, or the build unpacks its source and compiles it. So each
#    include directory and each source file of a pinned library goes through a
#    link with a name that stays, such as
#    $NIX_BUILD_TOP/.ccache-arguments/store-phosphor-libs.
#
# 2. A safe direct mode. In the direct mode ccache does not run the
#    preprocessor. It checks the content of the headers that an earlier compile
#    opened. It does not see a new header that comes first in the include path
#    or that __has_include finds, and then it returns the old object. So each
#    compile gets one more include directory, empty, with a name that is the
#    hash of everything that decides which headers exist: the names of the
#    files in the source, the CMake files, the inputs and the CMake flags of the
#    derivation. ccache hashes the include directories in the direct mode only.
#    When the hash changes, the direct mode finds nothing, and ccache compares
#    the output of the preprocessor. A compile with a precompiled header has no
#    direct mode, because ccache then hashes the include directories in both
#    modes.
#
# 3. The macros of a precompiled header. The output of the preprocessor does not
#    show a macro that changed, so ccache would return the old precompiled
#    header. It gets one more file to hash, which lists the macros. ccache
#    hashes the precompiled header itself for each file that uses it.

# The hash of the second point. It runs once, at the first compile of the
# derivation, which is the compiler check of the configure. $out is new for
# every change, so its path does not count. CMakeFiles holds directories with
# random names.
ccache_arguments_headers() (
  cd "$NIX_BUILD_TOP"
  tree=(find . -name CMakeFiles -prune -o -path ./.ccache-arguments -prune -o)
  {
    printf '%s\n' "${cmakeFlags:-}" "${buildInputs:-}" "${nativeBuildInputs:-}" "${propagatedBuildInputs:-}" \
      "${propagatedNativeBuildInputs:-}" | sed "s#${out:-/no/output}#out#g"
    # With the target of a link.
    "${tree[@]}" -printf '%p %l\n' | LC_ALL=C sort
    "${tree[@]}" -type f \( -name CMakeLists.txt -o -name '*.cmake' -o -name '*.in' \) -print0 | LC_ALL=C sort -z \
      | xargs -0 -r sha256sum
  } | sha256sum | cut -d ' ' -f 1
)

if [ -n "${NIX_BUILD_TOP:-}" ]; then
  ccache_state=$NIX_BUILD_TOP/.ccache-arguments
  ccache_pattern="^(-I|-isystem|-idirafter|-iquote)?((/nix/store/[0-9a-z]{32}-|$NIX_BUILD_TOP/.*/)"
  ccache_pattern+='(phosphor-[a-z-]+)-[0-9a-f]{40}[a-z-]*)(/.*)?$'
  ccache_new=()
  ccache_without_output=()
  ccache_previous=
  ccache_compiles=false
  ccache_precompiled=false
  ccache_header=
  mkdir -p "$ccache_state"
  for ccache_argument in "$@"; do
    ccache_changed=$ccache_argument
    if [[ $ccache_argument =~ $ccache_pattern ]]; then
      ccache_option=${BASH_REMATCH[1]}
      ccache_target=${BASH_REMATCH[2]}
      ccache_link=$ccache_state/source-${BASH_REMATCH[4]}
      [[ $ccache_target != /nix/store/* ]] || ccache_link=$ccache_state/store-${BASH_REMATCH[4]}
      ccache_rest=${BASH_REMATCH[5]}
      # A source file follows -c.
      case ${ccache_option:-$ccache_previous} in
        -I | -isystem | -idirafter | -iquote | -c)
          # Another compile can make the link first.
          [ -L "$ccache_link" ] || ln -sT "$ccache_target" "$ccache_link" 2>/dev/null || true
          # A second derivation of the same library keeps its own path.
          if [ "$(readlink "$ccache_link")" = "$ccache_target" ]; then
            ccache_changed=$ccache_option$ccache_link$ccache_rest
          fi
          ;;
      esac
    fi
    case $ccache_argument in
      -c) ccache_compiles=true ;;
      *c++-header) ccache_header=c++ ;;
      *c-header) ccache_header=c ;;
      # CMake makes a precompiled header from cmake_pch.hxx and uses it with
      # -include.
      *cmake_pch*) ccache_precompiled=true ;;
    esac
    ccache_new+=("$ccache_changed")
    if [ "$ccache_argument" != -o ] && [ "$ccache_previous" != -o ]; then
      ccache_without_output+=("$ccache_argument")
    fi
    ccache_previous=$ccache_argument
  done
  if [ "$ccache_header" = c++ ]; then
    export CCACHE_NODIRECT=true
    ccache_macros=$(mktemp "$ccache_state/macros.XXXXXX")
    # The compiler refuses a second -o.
    "$NIX_CI_CXX" "${ccache_without_output[@]}" -E -P -dD > "$ccache_macros"
    export CCACHE_EXTRAFILES=$ccache_macros
  elif [ "$ccache_header" = c ]; then
    # No repository precompiles a C header.
    export CCACHE_DISABLE=true
  elif $ccache_precompiled; then
    export CCACHE_NODIRECT=true
  elif $ccache_compiles; then
    if [ ! -e "$ccache_state/headers" ]; then
      ccache_arguments_headers > "$ccache_state/headers.$$"
      ln -T "$ccache_state/headers.$$" "$ccache_state/headers" 2>/dev/null || true
    fi
    ccache_headers=$ccache_state/headers-$(<"$ccache_state/headers")
    mkdir -p "$ccache_headers"
    ccache_new+=(-idirafter "$ccache_headers")
  fi
  set -- "${ccache_new[@]}"
fi
