# Momtahan lab PC settings. Copy this file next to the scripts on each lab PC (or share it) and
# edit it for your lab. No secrets here: the exam account's password is asked for at install.
@{
    # The lab master's portal (what students' kiosks open).
    MasterAddress   = '10.23.5.1'
    PortalPort      = 8443
    UseHttps        = $true

    # Our private CA's certificate (ca.crt), so the PCs trust the master's HTTPS certificate.
    # Leave empty only for a plain-HTTP trial.
    CaCertificate   = 'C:\Momtahan\ca.crt'

    # The local account students use. Standard user, nothing else on the PC uses it.
    ExamUser        = 'exam'

    # Exam mode also blocks USB storage on the whole PC (teaching mode restores it).
    BlockUsbStorage = $true
}
