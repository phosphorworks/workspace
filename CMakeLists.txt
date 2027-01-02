# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The workspace superbuild: every library repo and every app, from the sibling
# checkouts beside this one, in one build tree. For development only. The
# packaging repo never builds through it.
#
# The apps take each library through CPM, so the superbuild points each CPM
# package at its sibling checkout and adds the apps. The first app that asks
# for a library adds the sibling, and CPM hands every later request for the
# same name the copy already added, so each library is in the tree once. CPM
# prints one "version overridden" warning per library, which is expected.
#
# The superbuild does not add the libraries itself: a library sets up ECM, the
# KDE settings and its compile definitions only as the top-level project, and
# otherwise takes them from the app that adds it.

cmake_minimum_required(VERSION 3.25)

project(PhosphorWorkspace LANGUAGES C CXX)

if(NOT PROJECT_IS_TOP_LEVEL)
    message(FATAL_ERROR "The workspace superbuild is a top-level project only.")
endif()

# WORKSPACE_ROOT holds the main checkouts. A change set lives in worktrees,
# WORKSPACE_ROOT/.worktrees/<set>/<repo> (tools/change start). Run from the
# set's own workspace worktree, the superbuild takes each repository from the
# set's worktree where it has one, and from the main checkout otherwise. From
# the main checkout, -DWORKSPACE_CHANGE_SET=<set> does the same.
get_filename_component(_workspace_parent "${CMAKE_CURRENT_SOURCE_DIR}/.." ABSOLUTE)
get_filename_component(_workspace_grandparent "${_workspace_parent}/.." ABSOLUTE)
get_filename_component(_workspace_grandparent_name "${_workspace_grandparent}" NAME)
if(_workspace_grandparent_name STREQUAL ".worktrees")
    get_filename_component(WORKSPACE_ROOT "${_workspace_grandparent}/.." ABSOLUTE)
    get_filename_component(_workspace_set "${_workspace_parent}" NAME)
else()
    set(WORKSPACE_ROOT "${_workspace_parent}")
    set(_workspace_set "")
endif()
set(WORKSPACE_CHANGE_SET "${_workspace_set}" CACHE STRING
    "The change set (its folder under .worktrees) whose worktrees the superbuild builds")

# The source of REPO: the change set's worktree when it has one, else the main checkout.
function(workspace_repo_dir out repo)
    set(dir "${WORKSPACE_ROOT}/${repo}")
    if(WORKSPACE_CHANGE_SET AND EXISTS "${WORKSPACE_ROOT}/.worktrees/${WORKSPACE_CHANGE_SET}/${repo}/CMakeLists.txt")
        set(dir "${WORKSPACE_ROOT}/.worktrees/${WORKSPACE_CHANGE_SET}/${repo}")
        message(STATUS "Workspace: ${repo} from the change set ${WORKSPACE_CHANGE_SET}")
    endif()
    set(${out} "${dir}" PARENT_SCOPE)
endfunction()

# No tests: each repository builds and runs its own tests in its own build.
# A normal variable, so that no app's or library's option() turns them on.
set(BUILD_TESTING OFF)

# One CPM download cache for the whole tree (third-party archives, branding).
if(NOT DEFINED CPM_SOURCE_CACHE AND NOT DEFINED ENV{CPM_SOURCE_CACHE})
    set(CPM_SOURCE_CACHE "${CMAKE_CURRENT_SOURCE_DIR}/.cache/cpm" CACHE PATH "CPM download cache")
endif()

# Library repos, built from their sibling checkouts instead of the apps' pins.
# branding stays pinned: the apps take its release archive, which holds the
# generated icon trees the source repo does not.
set(WORKSPACE_LIBRARIES
    phosphor-libs
    phosphor-engine-libs
    phosphor-shell-libs
    phosphor-components
    phosphor-shader-packs
    phosphor-mode-scrolling
    phosphor-mode-tiling)
foreach(lib IN LISTS WORKSPACE_LIBRARIES)
    workspace_repo_dir(lib_dir ${lib})
    if(NOT EXISTS "${lib_dir}/CMakeLists.txt")
        message(FATAL_ERROR
            "${lib_dir} is missing. Run: vcs import --skip-existing --input workspace.repos ..")
    endif()
    set(CPM_${lib}_SOURCE "${lib_dir}" CACHE PATH "Checkout of ${lib}" FORCE)
endforeach()

# One set of install directories for every app, defined before any of them.
# Otherwise Afterglow's GNUInstallDirs caches the CMAKE_INSTALL_* names in its
# own scope, and on the next configure ECM in PlasmaZones and Lambent warns that
# KDE_INSTALL_* "got its value from CMAKE_INSTALL_*".
find_package(ECM REQUIRED NO_MODULE)
list(APPEND CMAKE_MODULE_PATH ${ECM_MODULE_PATH})
# ECM picks its KF6 variant and Qt tools by QT_MAJOR_VERSION, which no Qt
# package has set yet. Not find_package(Qt6) here: Qt6 includes GNUInstallDirs,
# the very thing that must come after this.
set(QT_MAJOR_VERSION 6)
include(KDEInstallDirs)

# Apps, in this order. PlasmaZones and Facet add phosphor-libs,
# phosphor-engine-libs and full phosphor-components (with shared QML modules)
# before Lambent adds phosphor-shell-libs and only phosphor-design. An app with
# no CMakeLists.txt yet (an empty repo) is skipped.
set(WORKSPACE_APPS PlasmaZones Facet Lambent Afterglow Phosphor Lumen Mullion Lanthorn)
set(WORKSPACE_BUILT_APPS "")
# The first app adds phosphor-libs, before Afterglow can ask for the package
# installer that only Afterglow links. It needs libarchive.
option(WORKSPACE_BUILD_Afterglow "Build Afterglow in the workspace" ON)
if(WORKSPACE_BUILD_Afterglow)
    set(PHOSPHOR_LIBS_PACKAGES ON)
endif()
foreach(app IN LISTS WORKSPACE_APPS)
    option(WORKSPACE_BUILD_${app} "Build ${app} in the workspace" ON)
    workspace_repo_dir(app_dir ${app})
    if(WORKSPACE_BUILD_${app} AND EXISTS "${app_dir}/CMakeLists.txt")
        add_subdirectory("${app_dir}" "${app}")
        list(APPEND WORKSPACE_BUILT_APPS ${app})
    endif()
endforeach()

if(NOT WORKSPACE_BUILT_APPS)
    message(FATAL_ERROR "No app to build. Every WORKSPACE_BUILD_<app> is OFF or its checkout is missing.")
endif()
message(STATUS "Workspace apps: ${WORKSPACE_BUILT_APPS}")

# One compile_commands.json at the workspace root, for clangd and Qt Creator
# across every repo.
if(CMAKE_EXPORT_COMPILE_COMMANDS)
    file(CREATE_LINK "${CMAKE_BINARY_DIR}/compile_commands.json"
         "${CMAKE_CURRENT_SOURCE_DIR}/compile_commands.json" SYMBOLIC)
endif()
