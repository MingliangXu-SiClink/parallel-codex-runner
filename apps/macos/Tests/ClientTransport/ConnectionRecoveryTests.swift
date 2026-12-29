import Foundation
import Testing
@testable import PCRRemoteMac

struct ConnectionRecoveryTests {
    @Test func reconnectWaitsHaveAFixedDeadlineAndResetOnSuccess() {
        var reconnect = RelayReconnectBackoff()
        var now = ContinuousClock.now
        #expect(!reconnect.isWaiting(at: now))
        for seconds in [5, 10, 20, 30, 30] {
            reconnect.recordFailure(at: now)
            let end = now + .seconds(seconds)
            while now < end {
                #expect(reconnect.isWaiting(at: now))
                #expect(reconnect.deadline == end)
                now += .seconds(1)
            }
            #expect(!reconnect.isWaiting(at: now))
        }
        reconnect.reset()
        #expect(reconnect.deadline == nil)
        reconnect.recordFailure(at: now)
        #expect(reconnect.deadline == now + .seconds(5))
    }

    @Test func losingTheStreamTwiceDoesNotAcknowledgeUnreadBacklog() {
        var cursor = EventStreamCursor()
        let initial = PcrEventStreamHandshakeBody(subscribed: true, revision: 40, resyncRequired: false)
        let resumed = PcrEventStreamHandshakeBody(subscribed: true, revision: 45, resyncRequired: false)
        let first = cursor.subscribe(initial)
        #expect(first == .current)
        #expect(cursor.revision == 40)
        _ = cursor.subscribe(resumed)
        #expect(cursor.revision == 40)
        cursor.received(41)
        cursor.received(42)
        _ = cursor.subscribe(resumed)
        #expect(cursor.revision == 42)
        cursor.received(41)
        #expect(cursor.revision == 42)
        cursor.received(45)
        #expect(cursor.revision == 45)
    }

    @Test func restoringAnOlderDatabaseRebasesBothSidesOfTheSubscription() {
        var cursor = EventStreamCursor()
        cursor.received(999)
        let previous = PcrEventStreamHandshakeBody(subscribed: true, revision: 1, resyncRequired: nil)
        let reconnect = cursor.subscribe(previous)
        #expect(reconnect == .resubscribe)
        #expect(cursor.revision == 1)
        let connected = cursor.subscribe(previous)
        #expect(connected == .current)
        cursor.received(2)
        #expect(cursor.revision == 2)
        let reset = cursor.subscribe(.init(subscribed: true, revision: 0, resyncRequired: true))
        #expect(reset == .resync)
        #expect(cursor.revision == 0)
        cursor.resync(to: 600)
        #expect(cursor.revision == 600)
    }
}
