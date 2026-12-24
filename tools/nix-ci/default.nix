# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The packages and checks of a repository's flake, built with a compiler cache.
# The Nix job of the shared CI (.github/workflows/cpp-ci.yml) builds these
# attributes in place of the ones of the flake:
#
#   nix build -f tools/nix-ci --argstr flake "git+file:///path/to/repo?shallow=1" checks
#
# Nix builds a derivation again as a whole when one file of its source changes.
# Inside the sandbox, ccache then compiles only the files whose input changed.
# Everything else stays as in the flake: the recipes, the phases, the tests,
# the sandbox and the compiler. The flake needs no change and holds no trace of
# the cache, so users build the plain package.
#
# The Nix daemon must map the cache into the sandbox as /ccache, writable for
# the build users:
#
#   extra-sandbox-paths = /ccache=/path/of/the/cache
#
# The ccache.conf of the cache holds its size limit.
{
  # The flake reference of the repository.
  flake,
  system ? builtins.currentSystem,
}:

let
  source = builtins.getFlake flake;
  inherit (source.inputs.nixpkgs) lib;

  # The environment of each compiler run. ccache runs behind the compiler
  # wrapper of nixpkgs, so it hashes the arguments that the wrapper adds too.
  compilerCache = pkgs: ''
    export CCACHE_DIR=/ccache
    export CCACHE_UMASK=000
    export CCACHE_COMPRESSLEVEL=5
    # Every file in the store has the same mtime, so the default check (mtime
    # and size) cannot tell two compilers apart. The path of the wrapper
    # names the compiler, the binutils and the C library.
    export CCACHE_COMPILERCHECK=string:${pkgs.stdenv.cc}
    # The source directory of a pinned archive has the commit in its name.
    export CCACHE_BASEDIR="$NIX_BUILD_TOP"
    export CCACHE_NOHASHDIR=true
    # random_seed: nixpkgs passes -frandom-seed with the hash of the output,
    # which is new for every change. The others are those of the Arch jobs.
    export CCACHE_SLOPPINESS=random_seed,pch_defines,time_macros,include_file_mtime,include_file_ctime
    NIX_CI_CXX=${pkgs.stdenv.cc.cc}/bin/g++
    source ${./ccache-arguments.sh}
  '';

  # nixpkgs with a stdenv that compiles through ccache, for the recipes of the
  # flake only. Qt, KDE and every other package stay as they are, so they
  # still come from cache.nixos.org.
  withCompilerCache =
    pkgs:
    let
      extend =
        previous: overlay:
        let
          final =
            previous
            // {
              callPackage = lib.callPackageWith final;
              # An overlay of the flake gets this package set as `final`.
              extend = extend final;
            }
            // overlay final previous;
        in
        final;
    in
    extend pkgs (
      _final: _previous: {
        stdenv = pkgs.ccacheStdenv.override { extraConfig = compilerCache pkgs; };
      }
    );

  inputs = source.inputs // {
    nixpkgs = source.inputs.nixpkgs // {
      legacyPackages = lib.mapAttrs (_: withCompilerCache) source.inputs.nixpkgs.legacyPackages;
    };
  };
  outputs = (import "${source}/flake.nix").outputs (inputs // { self = source // outputs; });

  pkgs = source.inputs.nixpkgs.legacyPackages.${system};
  package = outputs.packages.${system}.default;
in
{
  # What `nix flake check` builds.
  checks = pkgs.linkFarm "checks" (outputs.checks.${system} or { });

  default = package;

  # The derivations that the package builds from pinned sources, or null.
  dependencies = package.dependencies or null;

  # Its inputs are the libraries that the package was built with.
  devShell = outputs.devShells.${system}.default;

  # For the statistics.
  inherit (pkgs) ccache;
}
