# installer.ps1 : installe (ou met à jour) foret-homelab et foret-atelier sur le PC fixe et les branche à Claude Desktop.
# À lancer depuis le dossier décompressé, dans PowerShell (pas besoin d'administrateur) :
#   powershell -ExecutionPolicy Bypass -File .\installer.ps1
# Relançable sans risque : les configs existantes sont gardées, les entrées Claude sont remplacées.
# Sans l'atelier de montage : ajouter -SansAtelier

param([switch]$SansAtelier)

$ErrorActionPreference = 'Stop'
$Source  = $PSScriptRoot
$Base    = Join-Path $env:LOCALAPPDATA 'foret-homelab'
$Venv    = Join-Path $Base 'venv'
$Python  = Join-Path $Venv 'Scripts\python.exe'
$Exe     = Join-Path $Venv 'Scripts\foret-homelab.exe'
$Config  = Join-Path $Base 'config.toml'
$ExeAtelier    = Join-Path $Venv 'Scripts\foret-atelier.exe'
$ConfigAtelier = Join-Path $Base 'atelier.toml'

Write-Host '1/5 Python' -ForegroundColor Cyan
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "Lanceur Python 'py' introuvable. Installe Python 3.11 ou plus (Python Install Manager), puis relance."
}
$version = (& py -3 -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
if ([version]$version -lt [version]'3.11') { throw "Python $version trouvé, il faut 3.11 ou plus." }
Write-Host "   Python $version"

# Avant pip : Claude garde les programmes des MCP ouverts, et pip échoue alors avec WinError 32.
if (Get-Process claude -ErrorAction SilentlyContinue) {
    $rep = Read-Host '   Claude tourne encore (même fenêtre fermée). Le fermer maintenant ? (o/n)'
    if ($rep -ne 'o') { throw 'Ferme Claude (Stop-Process -Name claude -Force), puis relance ce script.' }
    Stop-Process -Name claude -Force
    Start-Sleep -Seconds 2
}

Write-Host "2/5 Installation dans $Base" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $Base | Out-Null
if (-not (Test-Path $Python)) { & py -3 -m venv $Venv }
& $Python -m pip install --quiet --disable-pip-version-check --upgrade pip
$Paquet = if ($SansAtelier) { $Source } else { "${Source}[atelier]" }
& $Python -m pip install --quiet --disable-pip-version-check $Paquet
if ($LASTEXITCODE -ne 0) { throw 'pip a échoué (message au-dessus).' }
if (-not (Test-Path $Exe)) { throw "Installation ratée : $Exe absent." }

Write-Host '3/5 Configuration' -ForegroundColor Cyan
if (-not (Test-Path $Config)) {
    Copy-Item (Join-Path $Source 'config.example.toml') $Config
    Write-Host '   Config créée : remplace les adresses MAC (et l IP de la passerelle), enregistre, ferme le Bloc-notes.' -ForegroundColor Yellow
    # Sous Windows 11, le Bloc-notes rend la main tout de suite : -Wait ne suffit pas, on attend Entrée.
    Start-Process notepad.exe -ArgumentList "`"$Config`""
    Read-Host '   Appuie sur Entrée une fois le fichier enregistré'
    Write-Host '   Attention à ne pas effacer le bloc de serveur-2 en supprimant celui de la passerelle.' -ForegroundColor Yellow
} else {
    Write-Host "   Config existante gardée : $Config"
}
# Créé ici et pas par le MCP : lancé par Claude Desktop (version Store), un fichier neuf dans AppData
# atterrirait dans le dossier privé du paquet au lieu d'ici.
$Audit = Join-Path $Base 'audit.log'
if (-not (Test-Path $Audit)) { New-Item -ItemType File -Path $Audit | Out-Null }
if (-not $SansAtelier) {
    if (-not (Test-Path $ConfigAtelier)) { Copy-Item (Join-Path $Source 'atelier.example.toml') $ConfigAtelier }
    $JournalAtelier = Join-Path $Base 'atelier.log'
    if (-not (Test-Path $JournalAtelier)) { New-Item -ItemType File -Path $JournalAtelier | Out-Null }
    Write-Host "   Atelier : $ConfigAtelier"
    & $ExeAtelier verifier --config $ConfigAtelier
}
& $Exe verifier --config $Config --ssh
if ($LASTEXITCODE -ne 0) {
    Write-Host '   Le test SSH a échoué (voir README, section Dépannage). On continue quand même.' -ForegroundColor Yellow
}

Write-Host '4/5 Claude Desktop' -ForegroundColor Cyan
$cfgStore     = Join-Path $env:LOCALAPPDATA 'Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json'
$cfgClassique = Join-Path $env:APPDATA 'Claude\claude_desktop_config.json'
if (Test-Path (Split-Path $cfgStore)) { $ClaudeCfg = $cfgStore } else { $ClaudeCfg = $cfgClassique }
Write-Host "   Fichier : $ClaudeCfg"
$texteActuel = ''
if (Test-Path $ClaudeCfg) {
    Copy-Item $ClaudeCfg "$ClaudeCfg.backup-foret-homelab" -Force
    $texteActuel = [IO.File]::ReadAllText($ClaudeCfg)
} else {
    New-Item -ItemType Directory -Force -Path (Split-Path $ClaudeCfg) | Out-Null
}
if ($texteActuel.Trim()) { $json = $texteActuel | ConvertFrom-Json } else { $json = [pscustomobject]@{} }
if (-not $json.PSObject.Properties['mcpServers']) {
    $json | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{})
}
$entrees = @{ 'foret-homelab' = [pscustomobject]@{ command = $Exe; args = @('stdio', '--config', $Config) } }
if (-not $SansAtelier) {
    $entrees['foret-atelier'] = [pscustomobject]@{ command = $ExeAtelier; args = @('stdio', '--config', $ConfigAtelier) }
}
foreach ($nom in $entrees.Keys) {
    $json.mcpServers | Add-Member -NotePropertyName $nom -NotePropertyValue $entrees[$nom] -Force
}
[IO.File]::WriteAllText($ClaudeCfg, ($json | ConvertTo-Json -Depth 30), (New-Object System.Text.UTF8Encoding $false))
Write-Host "   Entrées ajoutées : $(($entrees.Keys | Sort-Object) -join ', ') (sauvegarde à côté : .backup-foret-homelab)."

Write-Host '5/5 Terminé' -ForegroundColor Green
Write-Host '   Rouvre Claude : les nouveaux outils apparaissent dans les conversations reliées au PC.'
