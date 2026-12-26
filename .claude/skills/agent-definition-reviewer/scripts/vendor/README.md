# Vendored dependencies

`yaml/` is PyYAML 6.0.2, the pure-Python package from the PyPI sdist `pyyaml-6.0.2.tar.gz`
(sha256 `d584d9ec91ad65861cc08d42e834324ef890a082e591037abe114850ff7bbc3e`), `lib/yaml/` copied unmodified, with its
MIT `LICENSE`. It is vendored so the pre-commit hook runs on any Python 3.9+ without `pip install` (Homebrew and other
externally managed Pythons refuse one). The C extension (`cyaml`) is not included; PyYAML falls back to pure Python.

Update: download the sdist, check its sha256 against PyPI, replace `yaml/` with the new `lib/yaml/`, update this file.
