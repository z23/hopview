#pragma once

#include "probe.h"
#include "probeoptions.h"

namespace probe_cadence {
constexpr int maxHops = 30;
constexpr int responseTimeoutMs = 1500;
constexpr int burst = 4;
constexpr int burstSpacingMs = 12;

// Advance from the previous round deadline so wakeup jitter does not accumulate,
// but restart from now when already overdue so missed intervals never cause catch-up bursts.
template <typename TimePoint, typename Duration>
constexpr TimePoint nextRoundDeadline(TimePoint scheduled, TimePoint now, Duration interval) {
    const auto next = scheduled + interval;
    return next > now ? next : now + interval;
}
} // namespace probe_cadence

class ProbeSession : public QObject {
public:
    using QObject::QObject;
    virtual void cancel() = 0;
    virtual void finish() = 0;
    virtual void resolve(QString target, int family) = 0;
};

ProbeSession *newProbeSession(Probe *owner, qint64 id, int intervalMs, ProbeOptions options);
