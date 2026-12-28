#
# Copyright (C) 2023 Salvo Giangreco
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

# Onigiri debloat list
# - Add entries inside the specific partition containing that file (<PARTITION>_DEBLOAT+="")
# - DO NOT add the partition name at the start of any entry (eg. "/system/dpolicy_system")
# - DO NOT add a slash at the start of any entry (eg. "/dpolicy_system")

# Samsung Defex policy
SYSTEM_DEBLOAT+="
dpolicy_system
"
VENDOR_DEBLOAT+="
etc/dpolicy
"

# Samsung SIM Unlock
SYSTEM_DEBLOAT+="
system/bin/ssud
system/etc/init/ssu_dm1qxxx.rc
system/etc/init/ssu.rc
system/etc/permissions/privapp-permissions-com.samsung.ssu.xml
system/etc/sysconfig/samsungsimunlock.xml
system/lib64/android.security.securekeygeneration-ndk.so
system/lib64/libssu_keystore2.so
system/priv-app/SsuService
"

# Recovery restoration script
VENDOR_DEBLOAT+="
recovery-from-boot.p
bin/install-recovery.sh
etc/init/vendor_flash_recovery.rc
"

# Battery heatmap service: needs a sec_auth battery driver the Flip5 kernel does not have
SYSTEM_DEBLOAT+="
system/bin/heatmap
system/etc/init/init.sec-heatmap.rc
"

# Background app installers
# - OMCAgent5: downloads the CSC app lists (restore_<CSC>.json, appres.json and
#   server-pushed ones) after setup; One UI Home shows them as gray icons while offline
# - AppUpdateCenter: swaps stub apps for the full ones
# - MAPSAgent: app recommendations
SYSTEM_DEBLOAT+="
system/app/MAPSAgent
system/etc/permissions/privapp-permissions-com.samsung.android.app.omcagent.xml
system/etc/permissions/privapp-permissions-com.samsung.android.app.updatecenter.xml
system/priv-app/AppUpdateCenter
system/priv-app/OMCAgent5
"

# Samsung TTS voices: about 450 MB that One UI 9 no longer leaves room for. The engine and the
# English and Vietnamese voices stay; Samsung TTS gets the others from the Galaxy Store.
SYSTEM_DEBLOAT+="
system/app/SamsungTTSVoice_ar_AE_m00
system/app/SamsungTTSVoice_de_DE_f00
system/app/SamsungTTSVoice_es_ES_f00
system/app/SamsungTTSVoice_es_MX_f00
system/app/SamsungTTSVoice_es_US_f00
system/app/SamsungTTSVoice_fr_FR_f00
system/app/SamsungTTSVoice_hi_IN_f00
system/app/SamsungTTSVoice_id_ID_f00
system/app/SamsungTTSVoice_it_IT_f00
system/app/SamsungTTSVoice_pl_PL_f00
system/app/SamsungTTSVoice_pt_BR_f00
system/app/SamsungTTSVoice_ru_RU_f00
system/app/SamsungTTSVoice_th_TH_f00
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_ar_ae_m00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_de_de_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_es_es_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_es_mx_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_es_us_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_fr_fr_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_hi_in_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_id_id_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_it_it_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_pl_pl_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_pt_br_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_ru_ru_f00.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.SMT.lang_th_th_f00.xml
"

# Apps debloat
PRODUCT_DEBLOAT+="
app/AssistantShell
app/Chrome
app/DuoStub
app/Gmail2
app/Maps
app/YouTube
overlay/GmsConfigOverlaySearchSelector.apk
priv-app/Messages
priv-app/SearchSelector
"
SYSTEM_DEBLOAT+="
system/app/AutomationTest_FB
system/app/DRParser
system/app/DeviceKeystring
system/app/FacAtFunction
system/app/FactoryAirCommandManager
system/app/FactoryCameraFB
system/app/FBAppManager_NS
system/app/HMT
system/app/MoccaMobile
system/app/PlayAutoInstallConfig
system/app/SamsungCalendar
system/app/SamsungPassAutofill_v1
system/app/SilentLog
system/app/SmartReminder
system/app/WebManual
system/app/WlanTest
system/etc/init/digitalkey_init_nfc_tss2.rc
system/etc/init/samsung_pass_authenticator_service.rc
system/etc/permissions/privapp-permissions-com.microsoft.skydrive.xml
system/etc/permissions/privapp-permissions-com.samsung.android.app.kfa.xml
system/etc/permissions/privapp-permissions-com.samsung.android.authfw.xml
system/etc/permissions/privapp-permissions-com.samsung.android.carkey.xml
system/etc/permissions/privapp-permissions-com.samsung.android.cidmanager.xml
system/etc/permissions/privapp-permissions-com.samsung.android.dkey.xml
system/etc/permissions/privapp-permissions-com.samsung.android.game.gamehome.xml
system/etc/permissions/privapp-permissions-com.samsung.android.providers.factory.xml
system/etc/permissions/privapp-permissions-com.samsung.android.samsungpass.xml
system/etc/permissions/privapp-permissions-com.samsung.android.spayfw.xml
system/etc/permissions/privapp-permissions-com.sec.android.app.factorykeystring.xml
system/etc/permissions/privapp-permissions-com.sec.android.diagmonagent.xml
system/etc/permissions/privapp-permissions-com.sec.bcservice.xml
system/etc/permissions/privapp-permissions-com.sec.epdgtestapp.xml
system/etc/permissions/privapp-permissions-com.sec.facatfunction.xml
system/etc/permissions/privapp-permissions-com.sem.factoryapp.xml
system/etc/permissions/privapp-permissions-meta.xml
system/etc/permissions/signature-permissions-com.samsung.android.samsungpass.xml
system/etc/permissions/signature-permissions-com.samsung.android.samsungpassautofill.xml
system/etc/permissions/signature-permissions-com.samsung.android.spayfw.xml
system/etc/sysconfig/digitalkey.xml
system/etc/sysconfig/meta-hiddenapi-package-allowlist.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.android.dkey.xml
system/etc/sysconfig/preinstalled-packages-com.samsung.android.spayfw.xml
system/etc/sysconfig/samsungauthframework.xml
system/etc/sysconfig/samsungpassapp.xml
system/hidden/SmartTutor
system/lib64/librildump_jni.so
system/preload
system/priv-app/AuthFramework
system/priv-app/BCService
system/priv-app/CIDManager
system/priv-app/DiagMonAgent97
system/priv-app/DigitalKey
system/priv-app/FBInstaller_NS
system/priv-app/FBServices
system/priv-app/FactoryTestProvider
system/priv-app/GameHome
system/priv-app/ModemServiceMode
system/priv-app/OneDrive_Samsung_v3
system/priv-app/PaymentFramework
system/priv-app/SEMFactoryApp
system/priv-app/SamsungCarKeyFw
system/priv-app/SamsungPass
system/priv-app/SmartEpdgTestApp
"
