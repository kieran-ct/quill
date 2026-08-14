import EventKit
import Foundation

/// Watches the calendar for meetings about to start and offers to record them.
///
/// The microphone detector answers "are you in a call *now*"; this answers "are
/// you *due* in one". A scheduled call trips both, roughly a minute apart, so
/// `isCovering` lets the caller suppress the mic prompt for a meeting the
/// calendar already offered — being asked the same question twice is worse than
/// either prompt is good.
///
/// Calendar access alone is not enough to record anything, so a denied grant
/// degrades to mic detection rather than failing: the two triggers are
/// independent, and either one on its own is useful.
@MainActor
final class CalendarWatcher {
    /// Fires once per occurrence, `lead` seconds before it starts. The argument
    /// is the event title, for the prompt.
    var onMeetingDue: ((String) -> Void)?

    /// Polling, not just `EKEventStoreChanged`: that notification fires when the
    /// store *changes*, which is not the same question as whether a meeting has
    /// come due. The observer is still worth having, so an event accepted
    /// moments before it starts is noticed without waiting out a poll.
    private static let pollInterval: TimeInterval = 15

    /// How far back to look. Long enough to still see a meeting in progress
    /// (which `isCovering` needs), short enough to keep the fetch trivial.
    private static let lookback: TimeInterval = 6 * 3600

    /// Hosts that mean "this event happens on a call". Matched as substrings
    /// against the url, location and notes fields, because every calendar
    /// client puts the join link somewhere different.
    private static let conferenceHosts = [
        "zoom.us", "zoom.com", "meet.google.com", "teams.microsoft.com",
        "teams.live.com", "webex.com", "whereby.com", "gotomeeting.com",
        "bluejeans.com", "chime.aws", "meet.jit.si", "around.co",
        "slack.com/huddle", "discord.gg", "riverside.fm", "hopin.com",
    ]

    private let lead: TimeInterval
    private let store = EKEventStore()
    private var timer: Timer?
    private var observer: NSObjectProtocol?

    /// Occurrences already offered, mapped to when they end so the set can be
    /// pruned. Keyed by identifier *and* start date: a recurring event shares
    /// one `eventIdentifier` across every occurrence, so the identifier alone
    /// would offer the daily standup once and never again.
    private var offered: [String: Date] = [:]

    init(lead: TimeInterval) {
        self.lead = lead
    }

    /// Begin watching, requesting calendar access if it hasn't been asked for.
    func start() {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .fullAccess:
            beginPolling()
        case .notDetermined:
            store.requestFullAccessToEvents { [weak self] granted, error in
                // The completion arrives off the main thread.
                Task { @MainActor in
                    guard let self else { return }
                    if granted {
                        self.beginPolling()
                    } else {
                        self.log("calendar access denied\(error.map { ": \($0)" } ?? "") — scheduled meetings won't prompt")
                    }
                }
            }
        case .writeOnly:
            log("calendar access is write-only — scheduled meetings won't prompt")
        case .denied, .restricted:
            log("calendar access denied — System Settings → Privacy & Security → Calendars")
        @unknown default:
            log("calendar access in an unknown state — scheduled meetings won't prompt")
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        if let observer {
            NotificationCenter.default.removeObserver(observer)
            self.observer = nil
        }
    }

    /// True while a qualifying event that has already been offered is still
    /// running. The caller uses this to stay quiet about a meeting it has
    /// already asked about, however the answer came out — someone who declined
    /// the calendar prompt doesn't want the mic asking again thirty seconds
    /// later.
    func isCovering(_ now: Date = Date()) -> Bool {
        offered.contains { $0.value > now }
    }

    /// Forget that an occurrence was offered, so a later trigger may ask again.
    /// Not currently used for a decline — a "no" should stay "no" for the
    /// meeting — but recording started by hand clears the slate on stop.
    func reset() {
        offered.removeAll()
    }

    private func beginPolling() {
        guard timer == nil else { return }
        let timer = Timer.scheduledTimer(withTimeInterval: Self.pollInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
        // Polling is cheap but not free, and the run loop is shared with the
        // menu-bar ticker; a little slack keeps them from waking together.
        timer.tolerance = 5
        self.timer = timer
        observer = NotificationCenter.default.addObserver(
            forName: .EKEventStoreChanged, object: store, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
        poll()
    }

    private func poll() {
        let now = Date()
        offered = offered.filter { $0.value > now }

        let predicate = store.predicateForEvents(
            withStart: now.addingTimeInterval(-Self.lookback),
            end: now.addingTimeInterval(lead + Self.pollInterval),
            calendars: nil
        )

        for event in store.events(matching: predicate) {
            guard qualifies(event), let start = event.startDate, let end = event.endDate else { continue }
            // Due, and not already over.
            guard start <= now.addingTimeInterval(lead), end > now else { continue }
            let key = "\(event.eventIdentifier ?? event.title ?? "?")|\(start.timeIntervalSince1970)"
            guard offered[key] == nil else { continue }
            offered[key] = end

            let title = event.title?.trimmingCharacters(in: .whitespacesAndNewlines)
            onMeetingDue?(title?.isEmpty == false ? title! : "Untitled meeting")
        }
    }

    /// A meeting worth offering to record: something with other people in it,
    /// or somewhere to dial into. All-day blocks, cancellations and anything
    /// already declined are not meetings you're about to sit in.
    private func qualifies(_ event: EKEvent) -> Bool {
        guard !event.isAllDay, event.status != .canceled else { return false }
        if let me = event.attendees?.first(where: { $0.isCurrentUser }),
           me.participantStatus == .declined {
            return false
        }
        // Organiser plus one is the smallest real meeting; a solo block on a
        // shared calendar has one attendee or none.
        if (event.attendees?.count ?? 0) >= 2 { return true }
        return hasConferenceLink(event)
    }

    private func hasConferenceLink(_ event: EKEvent) -> Bool {
        let haystack = [
            event.url?.absoluteString,
            event.location,
            event.notes,
        ]
        .compactMap { $0 }
        .joined(separator: " ")
        .lowercased()

        guard !haystack.isEmpty else { return false }
        return Self.conferenceHosts.contains { haystack.contains($0) }
    }

    private func log(_ message: String) {
        FileHandle.standardError.write(Data("calendar: \(message)\n".utf8))
    }
}
