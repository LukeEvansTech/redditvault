#!/usr/bin/env python3
"""Web UI for browsing Reddit saved items."""

import os

from fieldkit import metrics, runs
from flask import Flask, jsonify

from .api import api_bp
from .auth import auth_bp
from .config import Config
from .extensions import login_manager
from .ledger import open_ledger
from .store import get_user, item_counts, open_db
from .views import views_bp


def create_app(config_class=Config):
    """Application factory."""
    # pylint: disable=redefined-outer-name  # gunicorn's module-level app
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Initialize extensions
    app.extensions["vault_db"] = open_db(app.config["DATABASE_URI"], app.instance_path)
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return get_user(int(user_id))

    # Register blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(views_bp)
    app.register_blueprint(api_bp)

    # No @login_required here: a Prometheus scraper and a kubelet probe have no session.
    @app.get("/health")
    def health():
        return jsonify(metrics.health(os.environ.get("APP_VERSION", "dev")))

    @app.get("/metrics")
    def prometheus_metrics():
        body = metrics.render(
            "redditvault", runs.last_success(open_ledger()), item_counts()
        )
        return body, 200, {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}

    return app


# For gunicorn: create_app() returns the app
app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG", "0") == "1")
