"""Запуск: python run.py"""
import sys

if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--convert-document":
    from app.core.intake import convert_file

    try:
        convert_file(sys.argv[2], sys.argv[3])
    except Exception as exc:
        with open(sys.argv[3] + ".error", "x", encoding="utf-8") as error_file:
            error_file.write(str(exc))
        sys.exit(1)
    sys.exit(0)

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
