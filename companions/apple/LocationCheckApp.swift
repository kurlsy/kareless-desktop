import CoreLocation
import SwiftUI
#if os(iOS)
import UIKit
#endif

@main
struct LocationCheckApp: App {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var check = LocationCheck()
    @State private var backgroundCheck = false
    @State private var delaySeconds = 60

    var body: some Scene {
        WindowGroup {
            VStack(alignment: .leading, spacing: 16) {
                Text("Location Check").font(.title)
                Text(check.status).accessibilityIdentifier("location-check-status")
                #if os(iOS)
                Toggle("Check while the device is locked", isOn: $backgroundCheck)
                if backgroundCheck {
                    Stepper("Check after \(delaySeconds) seconds", value: $delaySeconds, in: 15...300, step: 15)
                    Text("Start this check before locking. Set the delay so readings taken before restore are ignored.").font(.footnote)
                }
                #endif
                Button("Check for a fresh location") {
                    check.start(background: backgroundCheck, delay: backgroundCheck ? TimeInterval(delaySeconds) : 0)
                }
                Button("Stop checking") { check.stop() }
            }
            .padding()
            .onChange(of: scenePhase) { phase in
                if phase == .active { check.checkDeadline() }
            }
        }
    }
}

final class LocationCheck: NSObject, ObservableObject, CLLocationManagerDelegate {
    @Published private(set) var status = "Start a check after requesting GPS restore."
    private let manager = CLLocationManager()
    private var startedAt: Date?
    private var timeout: Timer?
    private var expiresAt: Date?
    private var requiresBackgroundReading = false
    #if os(iOS)
    private var endBackgroundActivity: (() -> Void)?
    #endif

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
    }

    func start(background: Bool, delay: TimeInterval) {
        stop()
        #if os(iOS)
        if background {
            let capabilities = Bundle.main.object(forInfoDictionaryKey: "UIBackgroundModes") as? [String] ?? []
            guard capabilities.contains("location") else {
                status = "This build needs the Background Modes → Location updates capability."
                return
            }
            guard UIApplication.shared.applicationState == .active else {
                status = "Open the companion before arming a locked check."
                return
            }
            if #available(iOS 17.0, *) {
                let activity = CLBackgroundActivitySession()
                endBackgroundActivity = { activity.invalidate() }
            }
            manager.allowsBackgroundLocationUpdates = true
            manager.showsBackgroundLocationIndicator = true
            manager.pausesLocationUpdatesAutomatically = false
        }
        #endif
        requiresBackgroundReading = background
        startedAt = Date().addingTimeInterval(delay)
        expiresAt = startedAt?.addingTimeInterval(45)
        status = "Waiting for a fresh location reading…"
        timeout = Timer.scheduledTimer(withTimeInterval: delay + 45, repeats: false) { [weak self] _ in
            self?.checkDeadline()
        }
        locationManagerDidChangeAuthorization(manager)
    }

    func checkDeadline() {
        guard let expiresAt, Date() >= expiresAt else { return }
        finish(requiresBackgroundReading
               ? "No qualifying background reading was recorded. Locked restore is unverified."
               : "No qualifying reading within 45 seconds. Restore is unverified.")
    }

    func stop() {
        timeout?.invalidate()
        timeout = nil
        startedAt = nil
        expiresAt = nil
        requiresBackgroundReading = false
        manager.stopUpdatingLocation()
        #if os(iOS)
        endBackgroundActivity?()
        endBackgroundActivity = nil
        if manager.allowsBackgroundLocationUpdates {
            manager.allowsBackgroundLocationUpdates = false
            manager.showsBackgroundLocationIndicator = false
            manager.pausesLocationUpdatesAutomatically = true
        }
        #endif
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        guard startedAt != nil else { return }
        switch manager.authorizationStatus {
        case .notDetermined: manager.requestWhenInUseAuthorization()
        case .authorizedAlways, .authorizedWhenInUse: manager.startUpdatingLocation()
        case .denied, .restricted: finish("Allow Location Services for this app to check restore.")
        @unknown default: finish("Location authorization could not be confirmed.")
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let startedAt, let expiresAt else { return }
        let now = Date()
        if now >= expiresAt {
            checkDeadline()
            return
        }
        #if os(iOS)
        if requiresBackgroundReading && UIApplication.shared.applicationState != .background {
            return
        }
        #endif
        for reading in locations.reversed() {
            let age = now.timeIntervalSince(reading.timestamp)
            guard reading.timestamp >= startedAt, (0...10).contains(age),
                  (0...100).contains(reading.horizontalAccuracy) else { continue }
            guard let source = reading.sourceInformation else {
                status = "Fresh reading received. Its source is unavailable."
                continue
            }
            if source.isSimulatedBySoftware {
                status = "Fresh reading is marked as simulated. Waiting for another reading…"
            } else if source.isProducedByAccessory {
                status = "Fresh reading came from an accessory. Waiting for a device reading…"
            } else {
                finish(requiresBackgroundReading
                       ? "Fresh device reading received in the background. It is not marked as simulated. Confirm the real area in Maps."
                       : "Fresh device reading is not marked as simulated. Confirm the real area in Maps.")
                return
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        if (error as? CLError)?.code != .locationUnknown {
            finish("Location Services could not complete the check.")
        }
    }

    private func finish(_ message: String) {
        stop()
        status = message
    }
}
