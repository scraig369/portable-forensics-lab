# Third-party notices

The [MIT license](LICENSE) covers the original Portable Forensics Lab code and documentation. Each third-party component retains its own license. Keep the notices with the corresponding files when redistributing a kit.

## Report fonts

Liberation Sans Regular, Bold, Italic and Bold Italic are included unmodified under the SIL Open Font License 1.1. The [font copyright and license notice](app/report_templates/fallback/LICENSE.txt) accompanies the files. The Word templates request Arial from the reader's system.

## Python packages in the Beta 2 bundle

The [package list](requirements.txt) specifies versions. The [lock file](runtime.lock) pins the SHA-256 digest of each unmodified Linux x86-64 wheel. Each wheel is a ZIP archive. Open its .dist-info directory for METADATA and license files. The table summarizes the project licenses. The full upstream texts and bundled component notices in the archives govern.

| Project license | Packages |
| --- | --- |
| MIT | annotated-doc, annotated-types, anyio, argon2-cffi, argon2-cffi-bindings, charset-normalizer, fastapi, pycparser, pydantic, pydantic-core, python-docx, SQLAlchemy, typing-inspection |
| MIT-0 | cffi |
| MIT-CMU | Pillow |
| MIT and PSF-2.0 | greenlet |
| BSD-3-Clause | click, h11, idna, Jinja2, lxml, MarkupSafe, Starlette, uvicorn |
| BSD | ReportLab |
| Apache-2.0 | python-multipart |
| Apache-2.0 or BSD-3-Clause | cryptography |
| PSF-2.0 | typing-extensions |
| BSD-3-Clause or Apache-2.0 for the bindings, separate PDFium notices | pypdfium2 |

### Additional resources inside the wheels

- ReportLab includes the Dark Garden font, its editable DarkGarden.sfd source, GPL terms and font exception, and Bitstream Vera notices in reportlab/fonts.
- The pypdfium2 wheel includes PDFium and component-specific notices in its licenses directory. Preserve those texts, including the notices for fonts and graphics libraries.
- Pillow includes codec and library notices in its LICENSE file. See also the LICENSES.txt file in lxml and the license texts in cryptography.

Docker, the Python base image, host operating system and browser are separate prerequisites. The development test client httpx is installed separately. Names of forensic tools in training lists identify equipment or software that users may record. The kit distributes no copies of those products.
