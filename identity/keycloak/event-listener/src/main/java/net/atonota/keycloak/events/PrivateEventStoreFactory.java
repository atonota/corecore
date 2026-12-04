package net.atonota.keycloak.events;

import jakarta.persistence.EntityManager;
import org.keycloak.connections.jpa.JpaConnectionProvider;
import org.keycloak.events.Event;
import org.keycloak.events.EventStoreProvider;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.jpa.JpaEventStoreProvider;
import org.keycloak.events.jpa.JpaEventStoreProviderFactory;
import org.keycloak.models.KeycloakSession;

/** Keeps Keycloak's JPA queries and expiry jobs while omitting IP addresses from new rows. */
public final class PrivateEventStoreFactory extends JpaEventStoreProviderFactory {

    @Override
    public int order() {
        return 1;
    }

    @Override
    public EventStoreProvider create(KeycloakSession session) {
        var connection = session.getProvider(JpaConnectionProvider.class);
        return new PrivateEventStore(session, connection.getEntityManager());
    }

    static final class PrivateEventStore extends JpaEventStoreProvider {

        PrivateEventStore(KeycloakSession session, EntityManager entityManager) {
            super(session, entityManager);
        }

        @Override
        public void onEvent(Event event) {
            Event stored = event.clone();
            stored.setIpAddress(null);
            super.onEvent(stored);
        }

        @Override
        public void onEvent(AdminEvent event, boolean includeRepresentation) {
            AdminEvent stored = new AdminEvent(event);
            stored.getAuthDetails().setIpAddress(null);
            super.onEvent(stored, includeRepresentation);
        }
    }
}
