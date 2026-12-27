import pytest
from fastapi.websockets import WebSocketDisconnect


def test_websocket_rejects_missing_authentication(client):
    with client.websocket_connect("/ws/live") as websocket:
        websocket.send_json({"type": "invalid"})
        with pytest.raises(WebSocketDisconnect) as exc:
            websocket.receive_json()

        assert exc.value.code == 4401


def test_websocket_rejects_invalid_token(client):
    with client.websocket_connect("/ws/live") as websocket:
        websocket.send_json({
            "type": "auth",
            "token": "invalid.jwt.token"
        })

        with pytest.raises(WebSocketDisconnect) as exc:
            websocket.receive_json()

        assert exc.value.code == 4401


def test_websocket_accepts_valid_authenticated_user(client, register_user):
    registered = register_user()
    token = registered["headers"]["Authorization"].replace("Bearer ", "")

    with client.websocket_connect("/ws/live") as websocket:
        websocket.send_json({
            "type": "auth",
            "token": token
        })

        response = websocket.receive_json()

        assert response["type"] == "authenticated"


def test_websocket_responds_to_ping(client, register_user):
    registered = register_user()
    token = registered["headers"]["Authorization"].replace("Bearer ", "")

    with client.websocket_connect("/ws/live") as websocket:
        websocket.send_json({
            "type": "auth",
            "token": token
        })

        assert websocket.receive_json()["type"] == "authenticated"

        websocket.send_json({"type": "ping"})

        response = websocket.receive_json()
        assert response["type"] == "pong"


def test_application_event_only_reaches_its_owner():
    import asyncio
    from unittest.mock import AsyncMock

    from main import broadcaster

    user_a_socket = AsyncMock()
    user_b_socket = AsyncMock()

    original_connections = broadcaster.active_websockets.copy()

    try:
        broadcaster.active_websockets.clear()
        broadcaster.active_websockets[user_a_socket] = "user-A"
        broadcaster.active_websockets[user_b_socket] = "user-B"

        asyncio.run(
            broadcaster.broadcast(
                "application_created",
                {
                    "application": {
                        "id": "APP-TEST-001",
                        "userId": "user-B",
                        "productName": "Test Product"
                    },
                    "activity": {}
                }
            )
        )

        user_a_socket.send_text.assert_not_awaited()
        user_b_socket.send_text.assert_awaited_once()

    finally:
        broadcaster.active_websockets.clear()
        broadcaster.active_websockets.update(original_connections)
