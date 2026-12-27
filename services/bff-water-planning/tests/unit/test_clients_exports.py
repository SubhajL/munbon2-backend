# Simple export test for BFF clients

def test_ridmsclient_is_exported_from_clients():
    from src.clients import RIDMSClient  # noqa: F401

