"""Keep the manuscript's PDF font resource order independent of installation paths."""
from pathlib import Path


class _FontPath(str):
    def __lt__(self, other):
        def reference_order(filename):
            name = Path(filename).name
            return (not name.startswith("DejaVu"), name)

        return reference_order(self) < reference_order(other)


def write_in_reference_order(writer, document):
    # Matplotlib 3.10 embeds fonts in sorted filename order. Keep lookup keys
    # compatible with the character tracker while ordering the two font families.
    original = document.fontNames
    try:
        document.fontNames = {_FontPath(path): resource for path, resource in original.items()}
        return writer(document)
    finally:
        document.fontNames = original
