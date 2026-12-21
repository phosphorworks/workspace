---
id: a-warning-from-a-worker-thread-corrupts-a-qtest-heap
title: A qWarning from a worker thread during a QtTest run can corrupt the heap
repos: [all]
domains: [cpp-qt, test]
added: 2026-12-20
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

In Qt 6.12 the message handler of QtTest reads the `QTest::failOnWarning` patterns of the running test with no lock.
The test thread adds those patterns (`QmlScene::load` of phosphor-design adds one in each test) and QtTest clears
them at the end of each test function. A `qWarning` or `qCWarning` from another thread at that moment crashes:
"corrupted double-linked list", SIGABRT or SIGSEGV in `QRegularExpression::pattern()`, at a boundary between two
test functions. In phosphor-components, `DesktopAppearanceSource` logged "cannot watch" from its own thread. Its
`test_theme_desktop` crashed once in six repeats. 20 GCC and 5 ASan repeats did not show it again.

A minimal QtTest shows it in every run. One `QThread` calls `qWarning` in a loop. A data-driven test function with
4000 rows calls `QTest::failOnWarning(QRegularExpression(...))` four times in each row. Plain and ASan builds both
crash. ThreadSanitizer cannot see this race, because both accesses are in the uninstrumented `libQt6Test`.

Rule: a library logs from its worker threads only through a queued call to the application thread, such as
`QMetaObject::invokeMethod(QCoreApplication::instance(), [..] { qCWarning(..) << ..; }, Qt::QueuedConnection)`.
Test that a warning of the worker comes from `QCoreApplication::instance()->thread()` with
`qInstallMessageHandler`.
