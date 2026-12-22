package au.com.ais.keycloak.webhook;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.stream.Collectors;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.models.RealmModel;
import org.keycloak.models.dblock.DBLockManager;
import org.keycloak.models.dblock.DBLockProvider;
import org.keycloak.models.utils.KeycloakModelUtils;
import org.keycloak.util.JsonSerialization;

final class AuditRealmSettings {

    private static final Path REALM_FILE = Path.of("/opt/keycloak/data/import/platform-realm.json");
    private static final String ADMIN_EVENTS_EXPIRATION = "adminEventsExpiration";

    private AuditRealmSettings() {
    }

    static void reconcile(KeycloakSessionFactory factory) {
        RealmEvents desired;
        try (var file = Files.newInputStream(REALM_FILE)) {
            desired = read(file);
        } catch (IOException exception) {
            throw new UncheckedIOException("Cannot read the packaged audit realm settings", exception);
        }

        KeycloakModelUtils.runJobInTransaction(factory, session -> {
            var lock = new DBLockManager(session).getDBLock();
            lock.waitForLock(DBLockProvider.Namespace.KEYCLOAK_BOOT);
            try {
                RealmModel realm = session.realms().getRealmByName(desired.realm());
                if (realm == null) {
                    throw new IllegalStateException("Cannot find the packaged audit realm");
                }
                apply(realm, desired);
            } finally {
                lock.releaseLock();
            }
        });
    }

    static RealmEvents read(InputStream file) throws IOException {
        return JsonSerialization.readValue(file, RealmEvents.class);
    }

    static void apply(RealmModel realm, RealmEvents desired) {
        var types = desired.enabledEventTypes();
        if (!types.equals(realm.getEnabledEventTypesStream().collect(Collectors.toSet()))) {
            realm.setEnabledEventTypes(types);
        }

        var listeners = realm.getEventsListenersStream().collect(Collectors.toSet());
        boolean removedLegacyListener = listeners.remove("jboss-logging");
        boolean addedWebhook = listeners.add(WebhookEventListenerProviderFactory.ID);
        if (removedLegacyListener || addedWebhook) {
            realm.setEventsListeners(listeners);
        }

        if (realm.isEventsEnabled() != desired.eventsEnabled()) {
            realm.setEventsEnabled(desired.eventsEnabled());
        }
        if (realm.getEventsExpiration() != desired.eventsExpiration()) {
            realm.setEventsExpiration(desired.eventsExpiration());
        }
        if (realm.isAdminEventsEnabled() != desired.adminEventsEnabled()) {
            realm.setAdminEventsEnabled(desired.adminEventsEnabled());
        }
        if (realm.isAdminEventsDetailsEnabled() != desired.adminEventsDetailsEnabled()) {
            realm.setAdminEventsDetailsEnabled(desired.adminEventsDetailsEnabled());
        }
        String adminExpiration = desired.attributes().get(ADMIN_EVENTS_EXPIRATION);
        if (!Objects.equals(realm.getAttribute(ADMIN_EVENTS_EXPIRATION), adminExpiration)) {
            realm.setAttribute(ADMIN_EVENTS_EXPIRATION, adminExpiration);
        }
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    record RealmEvents(String realm, Set<String> enabledEventTypes, Boolean eventsEnabled,
                       Long eventsExpiration, Boolean adminEventsEnabled,
                       Boolean adminEventsDetailsEnabled, Map<String, String> attributes) {

        RealmEvents {
            Objects.requireNonNull(realm, "Missing audit realm name");
            enabledEventTypes = Set.copyOf(enabledEventTypes);
            Objects.requireNonNull(eventsEnabled, "Missing user events setting");
            Objects.requireNonNull(eventsExpiration, "Missing user events expiration");
            Objects.requireNonNull(adminEventsEnabled, "Missing admin events setting");
            Objects.requireNonNull(adminEventsDetailsEnabled, "Missing admin event details setting");
            Objects.requireNonNull(attributes.get(ADMIN_EVENTS_EXPIRATION), "Missing admin events expiration");
        }
    }
}
