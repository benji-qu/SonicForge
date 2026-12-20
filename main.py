import sys

if __name__ == "__main__":
    # Ignore macOS Finder Process Serial Number argument (-psn_...) when launching the .app bundle
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    if args:
        from cli import main as cli_main
        sys.exit(cli_main(args))

    import flet as ft
    from ui.app import main as app_main
    from utils.logger import logger
    from utils.paths import configure_macos_flet_client

    logger.info("Starting SonicForge Application")
    configure_macos_flet_client()
    ft.run(app_main)
