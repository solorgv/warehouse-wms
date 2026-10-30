import sys

if __name__ == "__main__":
    if "--seed-demo-receipts" in sys.argv:
        sys.argv.remove("--seed-demo-receipts")
        from app.demo_receipts import main
    elif "--no-browser" in sys.argv:
        from app.server import main
    else:
        from app.desktop import main
    main()
