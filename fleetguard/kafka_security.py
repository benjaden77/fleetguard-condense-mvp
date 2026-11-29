"""Shared connection settings for the Condense Kafka producer and consumers."""

import base64


def kafka_connection_settings(environ, required):
    brokers = [broker.strip() for broker in required("KAFKA_BROKERS").split(",")]
    if not all(brokers):
        raise ValueError("KAFKA_BROKERS must contain a comma-separated list of broker addresses.")
    protocol = environ.get("KAFKA_SECURITY_PROTOCOL", "SASL_SSL").strip().upper()
    if protocol not in {"SASL_SSL", "SASL_PLAINTEXT"}:
        raise ValueError("KAFKA_SECURITY_PROTOCOL must be SASL_SSL or SASL_PLAINTEXT.")
    mechanism = required("KAFKA_SASL_MECHANISM").strip().upper()
    if mechanism not in {"PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"}:
        raise ValueError("KAFKA_SASL_MECHANISM must be PLAIN, SCRAM-SHA-256, or SCRAM-SHA-512.")
    if protocol == "SASL_PLAINTEXT" and mechanism == "PLAIN":
        raise ValueError("The PLAIN authentication mechanism requires TLS.")

    settings = {
        "bootstrap.servers": ",".join(brokers),
        "security.protocol": protocol,
        "sasl.mechanism": mechanism,
        "sasl.username": required("KAFKA_USERNAME"),
        "sasl.password": required("KAFKA_PASSWORD"),
    }
    if protocol == "SASL_SSL":
        settings.update({
            "enable.ssl.certificate.verification": True,
            "ssl.endpoint.identification.algorithm": "https",
        })
    certificate = environ.get("KAFKA_CA_BASE64")
    if certificate:
        if protocol != "SASL_SSL":
            raise ValueError("KAFKA_CA_BASE64 requires SASL_SSL.")
        try:
            settings["ssl.ca.pem"] = base64.b64decode(certificate.strip(), validate=True).decode("ascii")
        except ValueError:
            raise ValueError("KAFKA_CA_BASE64 must contain a Base64-encoded PEM certificate.") from None
    return settings
