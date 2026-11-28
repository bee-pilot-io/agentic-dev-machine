"""Packt die Erweiterung ohne vsce als .vsix (ist nur ein ZIP mit Manifest)."""
import json, zipfile, pathlib
here = pathlib.Path(__file__).parent
pkg = json.loads((here / "package.json").read_text())
# Texte der package.json über VS-Code-l10n (package.nls*.json); fürs Manifest gilt die Standardsprache (package.nls.json)
nls = json.loads((here / "package.nls.json").read_text()) if (here / "package.nls.json").exists() else {}
nls_dateien = sorted(p.name for p in here.glob("package.nls*.json"))
for k in ("displayName", "description"):
    v = pkg.get(k, "")
    if v.startswith("%") and v.endswith("%"):
        pkg[k] = nls.get(v[1:-1], v)
name = f"{pkg['name']}-{pkg['version']}.vsix"
manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="{pkg['name']}" Version="{pkg['version']}" Publisher="{pkg['publisher']}"/>
    <DisplayName>{pkg['displayName']}</DisplayName>
    <Description xml:space="preserve">{pkg['description']}</Description>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{pkg['engines']['vscode']}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace"/>
    </Properties>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/></Assets>
</PackageManifest>"""
types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension=".json" ContentType="application/json"/><Default Extension=".js" ContentType="application/javascript"/>
<Default Extension=".svg" ContentType="image/svg+xml"/><Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>"""
with zipfile.ZipFile(here / name, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", types)
    z.writestr("extension.vsixmanifest", manifest)
    for f in ("package.json", "extension.js", "media/icon.svg", *nls_dateien):
        z.write(here / f, f"extension/{f}")
print(name)
