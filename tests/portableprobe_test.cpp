#include "nativeecho.h"
#include "probe.h"
#include "probesession.h"
#ifdef Q_OS_MACOS
#include "macresolver.h"
#include <QPointer>
#endif
#include <QElapsedTimer>
#include <QThread>
#include <QTimer>
#include <QtTest>
#include <chrono>

namespace {
const QString target = QStringLiteral("192.0.2.10"), router = QStringLiteral("192.0.2.1");

struct Script {
    std::function<void(quint64, int, const NativeEcho::Reply &)> send;
    QList<quint64> discarded;
    int rounds = 0;
} script;

class ScriptedEcho final : public NativeEcho {
public:
    explicit ScriptedEcho(Reply reply) : reply_(std::move(reply)) {}
    void send(quint64 token, int ttl) override {
        if (ttl == 255) ++script.rounds;
        script.send(token, ttl, reply_);
    }
    void discard(quint64 token) override { script.discarded.append(token); }
    QVariantMap route() const override { return {{"sourceAddress", "192.0.2.2"}}; }
private:
    Reply reply_;
};
}

std::unique_ptr<NativeEcho> openNativeEcho(const QHostAddress &, const ProbeOptions &,
                                          NativeEcho::Reply reply, QString &) {
    return std::make_unique<ScriptedEcho>(std::move(reply));
}

class PortableProbeTest : public QObject {
    Q_OBJECT
private slots:
    void init() { script = {}; }

#ifdef Q_OS_MACOS
    void cancelNativeNameLookups() {
        int lateCallbacks = 0;
        QList<QHostAddress> addresses;
        QString error;
        bool completed = false;
        QObject context;
        auto *forward = lookupMacHost("localhost", 4, &context,
            [&](const QList<QHostAddress> &, const QString &) { ++lateCallbacks; });
        QVERIFY(forward);
        delete forward; // Stopping a probe cancels its pending forward lookup.

        QPointer<QObject> reverse;
        {
            QObject owner;
            reverse = lookupMacPtr(QHostAddress::LocalHost, &owner, [&](const QString &) { ++lateCallbacks; });
            QVERIFY(reverse);
        }
        QVERIFY(reverse.isNull()); // Desktop teardown releases pending reverse lookups.

        lookupMacHost("localhost", 4, &context, [&](const QList<QHostAddress> &result, const QString &message) {
            addresses = result;
            error = message;
            completed = true;
        });
        QTRY_VERIFY_WITH_TIMEOUT(completed, 5000);
        QVERIFY2(error.isEmpty(), qPrintable(error));
        QVERIFY(addresses.contains(QHostAddress::LocalHost));
        QCOMPARE(lateCallbacks, 0);
    }
#endif

    void overlappingRounds() {
        Probe probe;
        probe.setPreviewSession(7);
        QVector<Sample> recorded;
        connect(&probe, &Probe::samples, this, [&](const QVector<Sample> &batch) { recorded += batch; });
        QSignalSpy finished(&probe, &Probe::finished), preview(&probe, &Probe::replyReceived);
        quint64 silent = 0;
        bool secondFinishedEarly = false;
        script.send = [&](quint64 token, int ttl, const NativeEcho::Reply &reply) {
            if (ttl == 1 && script.rounds == 1) {
                silent = token;
            } else if (ttl == 1) {
                reply(token, {{}, -2, false, {"local-unsent", {}, -1, -1, 0, 22}});
            } else {
                reply(token, {target, 3.5, true, {}});
                if (ttl == 2 && script.rounds == 2) {
                    secondFinishedEarly = recorded.isEmpty() && !script.discarded.contains(silent);
                    probe.finish(7);
                }
            }
        };
        probe.start(7, target, 4, 250, "icmp");
        QTRY_COMPARE_WITH_TIMEOUT(finished.size(), 1, 5000);
        QVERIFY(secondFinishedEarly);
        QCOMPARE(script.rounds, 2);
        QCOMPARE(script.discarded, QList<quint64>{silent});
        QCOMPARE(preview.size(), 4); // Endpoint and TTL 2, independently, in each round.
        QCOMPARE(recorded.size(), 6);
        QVERIFY(recorded[0].timeMs < recorded[3].timeMs);
        for (int i = 0; i < recorded.size(); ++i) {
            QCOMPARE(recorded[i].hop, i % 3);
            QCOMPARE(recorded[i].timeMs, recorded[(i / 3) * 3].timeMs);
            if (i % 3 != 1) {
                QVERIFY(recorded[i].destination);
                QCOMPARE(recorded[i].rttMs, 3.5);
            }
        }
        QCOMPARE(recorded[1].rttMs, -1.0);
        QVERIFY(recorded[1].failure.kind.isEmpty());
        QCOMPARE(recorded[4].rttMs, -2.0);
        QCOMPARE(recorded[4].failure.kind, QStringLiteral("local-unsent"));
        QCOMPARE(recorded[4].failure.systemError, 22);
    }

    void routeGrowth() {
        Probe probe;
        QVector<QVector<Sample>> rounds;
        connect(&probe, &Probe::samples, this, [&](const QVector<Sample> &batch) { rounds.append(batch); });
        QSignalSpy finished(&probe, &Probe::finished), measurements(&probe, &Probe::measurement);
        script.send = [&](quint64 token, int ttl, const NativeEcho::Reply &reply) {
            const int round = script.rounds;
            QTimer::singleShot(0, &probe, [&, token, ttl, reply, round] {
                const bool destination = ttl >= (round == 1 ? 2 : 3);
                reply(token, {destination ? target : router, 2, destination, {}});
                if (round == 3 && ttl == 3) probe.finish(11);
            });
        };
        probe.start(11, target, 4, 250);
        QTRY_COMPARE_WITH_TIMEOUT(finished.size(), 1, 5000);
        QCOMPARE(measurements.size(), 1);
        QCOMPARE(measurements.first()[2].toMap()["sourceAddress"].toString(), QStringLiteral("192.0.2.2"));
        QCOMPARE(rounds.size(), 3);
        QCOMPARE(rounds[0].size(), 3);
        QCOMPARE(rounds[1].size(), 3);
        QCOMPARE(rounds[2].size(), 4);
        QVERIFY(rounds[0].last().destination && !rounds[1].last().destination && rounds[2].last().destination);
        QCOMPARE(rounds[1].last().address, router);
        for (const auto &round : rounds) {
            QCOMPARE(round.first().hop, 0);
            QVERIFY(round.first().destination);
            QCOMPARE(round.first().address, target);
        }
    }

    void cancelOutstanding() {
        Probe probe;
        QList<quint64> outstanding;
        script.send = [&](quint64 token, int, const NativeEcho::Reply &) { outstanding.append(token); };
        QSignalSpy samples(&probe, &Probe::samples);
        probe.start(12, target, 4, 1000, "icmp");
        QVERIFY(outstanding.size() > 1);
        probe.stop(12);
        QCOMPARE(script.discarded, outstanding);
        QCOMPARE(samples.size(), 0);
        QCoreApplication::sendPostedEvents(nullptr, QEvent::DeferredDelete);
        QCOMPARE(samples.size(), 0);
    }

    void stopInsideFirstHopReply() {
        Probe probe;
        probe.setPreviewSession(20);
        QList<int> hops;
        quint64 endpoint = 0;
        script.send = [&](quint64 token, int ttl, const NativeEcho::Reply &reply) {
            hops.append(ttl);
            if (ttl == 255) endpoint = token;
            else reply(token, {router, 2, false, {}});
        };
        connect(&probe, &Probe::replyReceived, &probe, [&](qint64 id) { probe.stop(id); });
        QSignalSpy samples(&probe, &Probe::samples);
        probe.start(20, target, 4, 250);
        QCoreApplication::sendPostedEvents(nullptr, QEvent::DeferredDelete);
        QCOMPARE(hops, QList<int>({255, 1}));
        QCOMPARE(script.discarded, QList<quint64>{endpoint});
        QCOMPARE(samples.size(), 0);
    }

    void roundCadenceDoesNotDrift() {
        Probe probe;
        QElapsedTimer clock;
        QList<qint64> roundTimes;
        QSignalSpy finished(&probe, &Probe::finished);
        script.send = [&](quint64 token, int ttl, const NativeEcho::Reply &reply) {
            if (ttl == 255) {
                if (!clock.isValid()) clock.start();
                roundTimes.append(clock.elapsed());
                if (roundTimes.size() == 1) {
                    // Delay the event loop across the second round's 250 ms deadline so round 2 wakes ~100 ms late.
                    QTimer::singleShot(160, Qt::PreciseTimer, &probe, [] { QThread::msleep(190); });
                } else if (roundTimes.size() == 3) {
                    probe.finish(25);
                }
            }
            reply(token, {target, 1.0, true, {}});
        };
        probe.start(25, target, 4, 250, "icmp");
        QTRY_COMPARE_WITH_TIMEOUT(finished.size(), 1, 5000);
        QCOMPARE(roundTimes.size(), 3);
        QVERIFY2(roundTimes[1] >= 330, qPrintable(QString("Expected delayed round 2, got %1 ms").arg(roundTimes[1])));
        // Round 3 must stay anchored to the 500 ms phase rather than drifting to round2 + 250 ms (~600 ms).
        const qint64 gapAfterLateRound = roundTimes[2] - roundTimes[1];
        QVERIFY2(gapAfterLateRound < 200,
                 qPrintable(QString("Round 3 drifted after late round 2: t=%1, %2, %3 ms (gap %4 ms)")
                                .arg(roundTimes[0]).arg(roundTimes[1]).arg(roundTimes[2]).arg(gapAfterLateRound)));
    }

    void roundDeadlineSchedule() {
        using namespace std::chrono_literals;
        using Clock = std::chrono::steady_clock;

        // Repeated late wakeups stay locked to the original phase.
        qint64 deadline = 0;
        for (int i = 0; i < 4; ++i)
            deadline = probe_cadence::nextRoundDeadline(deadline, qint64(i) * 250 + 40, qint64(250));
        QCOMPARE(deadline, qint64(1000));

        // Exact boundary and overdue stalls restart from now without emitting catch-up rounds.
        QCOMPARE(probe_cadence::nextRoundDeadline(qint64(250), qint64(500), qint64(250)), qint64(750));
        QCOMPARE(probe_cadence::nextRoundDeadline(qint64(250), qint64(900), qint64(250)), qint64(1150));

        // Works identically with steady_clock time points used by LinuxProbeSession.
        const auto start = Clock::now();
        const auto afterLate = probe_cadence::nextRoundDeadline(start + 250ms, start + 340ms, 250ms);
        QCOMPARE(afterLate, start + 500ms);
        const auto afterStall = probe_cadence::nextRoundDeadline(start + 250ms, start + 800ms, 250ms);
        QCOMPARE(afterStall, start + 1050ms);
    }
};

QTEST_GUILESS_MAIN(PortableProbeTest)
#include "portableprobe_test.moc"
