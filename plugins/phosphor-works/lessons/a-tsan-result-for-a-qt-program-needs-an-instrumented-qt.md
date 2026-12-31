---
id: a-tsan-result-for-a-qt-program-needs-an-instrumented-qt
title: ThreadSanitizer gives no valid result for a Qt test until QtCore and QtTest are built with it
repos: [all]
domains: [cpp-qt, test, build]
added: 2026-12-30
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Seen with Qt 6.12.1 and the libtsan of GCC 16.2.1. With the Qt of the system, some test programs hung
or stopped early. With the join function below, 31 programs gave 9785 reports there. With an instrumented Qt too, all
31 came to their end, and 108 reports stayed.

**Count only a run that prints its totals.** With `TSAN_OPTIONS=exitcode=0`, a program that the sanitizer stops also
ends with code 0. So ctest shows "Passed" for a test that stopped in its first row. Search for the `Totals:` line of
each program, and search the log for `CHECK failed`.

**The program stops with `CHECK failed: sanitizer_thread_registry.cpp:186 "((live_.try_emplace(user_id, tid).second))
!= (0)"`.** Qt joins its threads with `pthread_clockjoin_np`, and libtsan does not intercept that call. A new thread
with the same `pthread_t` then fails the check. The "thread leak" report at `QThread::start` has the same cause. Put
this in the test executable, only for the sanitizer build:

```cpp
#include <cerrno>
#include <pthread.h>
#include <time.h>
#include <unistd.h>

extern "C" __attribute__((visibility("default"))) int pthread_clockjoin_np(pthread_t thread, void** result,
                                                                           clockid_t clock, const timespec* end)
{
    if (!end) {
        return ::pthread_join(thread, result);
    }
    for (;;) {
        if (const int error = ::pthread_tryjoin_np(thread, result); error != EBUSY) {
            return error;
        }
        timespec now{};
        ::clock_gettime(clock, &now);
        if (now.tv_sec > end->tv_sec || (now.tv_sec == end->tv_sec && now.tv_nsec >= end->tv_nsec)) {
            return ETIMEDOUT;
        }
        ::usleep(200);
    }
}
```

**The program hangs, and gdb shows a fake libc function below `__asan_backtrace_open` or `__asan_backtrace_close`.** A
test that replaces `fcntl()` or `close()` also gets the calls that the sanitizer makes to look up names for a report.
A lock in the fake (an `std::atomic<std::shared_ptr>`, or the guard of a static variable) then waits for that report,
and the report waits for the fake. Set `symbolize=0` in `TSAN_OPTIONS`, and give the offsets to `llvm-symbolizer --obj`
after the run. In the fake, pass each call that the test does not need to the system before the first lock or static
variable.

**Build QtCore and QtTest with the sanitizer.** The queue and the locks of the system Qt are invisible to the
sanitizer, so each object that goes through a queued call looks like a race. Take `qtbase` of the same version as the
system Qt, and check its SHA-256. `$Q` is an empty folder with the source in `$Q/src`. Nothing is installed:

```sh
cmake -G Ninja -S $Q/src -B $Q/build -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_INSTALL_PREFIX=$Q/none \
  -DQT_BUILD_TESTS=OFF -DQT_BUILD_EXAMPLES=OFF -DQT_BUILD_DOCS=OFF -DFEATURE_sanitize_thread=ON \
  -DFEATURE_glib=ON -DFEATURE_icu=ON -DFEATURE_journald=ON -DFEATURE_system_pcre2=ON \
  -DFEATURE_system_doubleconversion=ON -DFEATURE_system_zlib=ON -DFEATURE_zstd=ON \
  -DFEATURE_reduce_relocations=ON -DFEATURE_no_direct_extern_access=ON \
  -DFEATURE_gui=OFF -DFEATURE_widgets=OFF -DFEATURE_sql=OFF
cmake --build $Q/build -j4 --target Core Test
```

Build the tests as usual against the headers of the system Qt, with `-fsanitize=thread -g -O1`. Only the run uses the
private Qt. `ldd` with the same variable must show `libQt6Core` and `libQt6Test` from `$Q`:

```sh
cmake --preset dev -B build-tsan -DCMAKE_CXX_FLAGS="-fsanitize=thread -g -O1" \
  -DCMAKE_EXE_LINKER_FLAGS=-fsanitize=thread -DCMAKE_SHARED_LINKER_FLAGS=-fsanitize=thread
export LD_LIBRARY_PATH=$Q/build/lib
export TSAN_OPTIONS="log_path=$PWD/build-tsan/tsan/run log_exe_name=1 exitcode=0 history_size=7 report_signal_unsafe=0"
TSAN_OPTIONS="$TSAN_OPTIONS symbolize=0" ctest --test-dir build-tsan -j4 -V
```

Make the folder of `log_path` first. A `TIMEOUT` property of a test can be too short for the sanitizer. Raise it in the
`CTestTestfile.cmake` files of that build folder only.

**Two kinds of reports inside Qt stay:**

- "data race on vptr" with `QObject::~QObject()` on both sides. Two connected objects are destroyed in two threads at
  the same time. The destructor of the sender waits for the lock of the receiver, so the sender still exists.
- `QObject::deleteLater()` against `doActivate()` or `QObject::isWidgetType()`. `deleteLater()` writes a bit field with
  no lock that the readers use. A FIXME in `qobject.cpp` names it.

Check the frames of each such report before you call it known. A test helper that waits for the end of a thread through
`/proc/self/task` also gives a false report, because the sanitizer does not see that wait. Glib and libstdc++ are still
not instrumented, and one run shows only the races of that run.
