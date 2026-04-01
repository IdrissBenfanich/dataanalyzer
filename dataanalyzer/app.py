"""DataAnalyzer – Application entry point"""
from flask import Flask
from config import Config
from extensions import init_app

from routes.auth          import auth_bp
from routes.admin         import admin_bp
from routes.home          import home_bp
from routes.merge         import merge_bp
from routes.visualization import viz_bp
from routes.prediction    import pred_bp
from routes.ai_agent      import ai_agent_bp


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)
    init_app(app)

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(home_bp)
    app.register_blueprint(merge_bp)
    app.register_blueprint(viz_bp)
    app.register_blueprint(pred_bp)
    app.register_blueprint(ai_agent_bp)

    from flask import render_template as _rt

    @app.errorhandler(403)
    def forbidden(e):  return _rt("403.html"), 403
    @app.errorhandler(404)
    def not_found(e):  return _rt("403.html"), 404

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(debug=True, port=5000)
