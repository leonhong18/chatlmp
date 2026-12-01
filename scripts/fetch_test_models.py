#!/usr/bin/env python3
"""Download the public network models the importer tests use (never into git), and verify every checksum.

    uv run python -I scripts/fetch_test_models.py            # everything (about 400 MB, mostly ENTSO-E zips)
    uv run python -I scripts/fetch_test_models.py psse       # PSS/E RAW test files only (small)
    uv run python -I scripts/fetch_test_models.py cgmes      # CGMES conformity models only
    uv run python -I scripts/fetch_test_models.py pypsa      # PyPSA's scigrid-de example (CSV folder, 0.8 MB)

Files land in $CHATLMP_DATA/cases/psse-tests/<source>/, cases/cgmes/<model>/ and cases/pypsa-examples/<name>/,
with a SOURCE.txt. Public data only, no logins, forms or keys. Sources and terms (checked 2026-10-12):
  psse-tests/matpower     MATPOWER 8.1 lib/t PSS/E test files (BSD-3-Clause code; MATPOWER notes case data is not
                          covered by its licence).
  psse-tests/powermodels  PowerModels.jl v0.21.7 test/data/pti and matpower equivalents (BSD-3-Clause).
  psse-tests/veragrid     VeraGrid (formerly GridCal) v35 node-breaker test files (MPL-2.0).
  cgmes/*                 ENTSO-E CGMES conformity test configurations, from the official packages linked on
                          https://www.entsoe.eu/data/cim/cim-conformity-and-interoperability/ , and a few models from
                          pandapower's mirror. CC BY-NC-SA 4.0 (non-commercial, attribution to ENTSO-E, share-alike)
                          per the v3-0-3 package's LICENSE; "provided by ENTSO-E 'as it is'". Local testing only:
                          never redistribute them.
  pypsa-examples/*        PyPSA v1.2.4's example CSV folders (examples/networks/), CC-BY-4.0 (PyPSA Contributors). The two small ones
                          (ac-dc-meshed, storage-hvdc) are test fixtures in git instead (tests/fixtures/pypsa/).
Downloaded files are data: they are parsed, never executed.
"""
from __future__ import annotations

import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

from chatlmp.config import DATA
ENTSOE = "https://www.entsoe.eu/Documents/CIM_documents/Grid_Model_CIM/"
OFFICIAL = {'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip': '03c917c1a05508988c5a44961dfb6dab1b1039b8f86dfdb2f7637f3784b7ed9e',
 'CGMES_v2.4.15_TestConfigurations_v4.0.3.zip': '2b4dc13c60449e3f09d176d33f146a58a8b2589e60faed5b0b579f74495b28d0'}
PSSE = {'matpower': {'files': [['t_case9_save2psse.raw',
                         '40a80469efd652b376836758087c71719ff5ffc20df5a0ad963a0ac58d274079'],
                        ['t_psse_case.raw', '337ee71ce75e6f0c831795f7b0d748c637f3b0fa80f83445a6b8445b945c930a'],
                        ['t_psse_case2.raw', '3b0ad7e7e547e47442451ec085f8da5d614068622c9868523efa4c6da6b87682'],
                        ['t_psse_case3.raw', '9d18f69c8c5f48103e786ea32d66d10abec79e4cc1d030112fec80f8eb67167b'],
                        ['t_case9_save2psse.m', '537e69e99d65ba9d82333747b4f222412092b8d791ffe01063309b899d170685'],
                        ['t_psse_case2.m', 'c3786d4fa162b18b317250f492928867dd8d0be11a6c31aa1caace692189485e'],
                        ['t_psse_case3.m', '8a1fba34c40b8c58007f9bf334244cd32a53f606f0d5aca7de30844a0ec506d3'],
                        ['t_psse.m', '219594ebb44708b1d321a3d6a11090f911f73b27490f073a4f028baebdd961ce']],
              'url_base': 'https://raw.githubusercontent.com/MATPOWER/matpower/8.1/lib/t/'},
 'powermodels': {'files': [['pti/case0.raw', '337ee71ce75e6f0c831795f7b0d748c637f3b0fa80f83445a6b8445b945c930a'],
                           ['pti/case14.raw', '045e1e125036a5caa24e79af3ca2f461c39e56496293f2eef36074a2d4acb7fa'],
                           ['pti/case24.raw', 'aebc6b6f65fa15da3eac35067c4a57a5b96a83cecc28f208a9c9a3ba93267eaa'],
                           ['pti/case3_2wtf_vmon0.raw',
                            '09103151ee9d850bdfbd3d6461ee12a59685aa459d24efc664ea3f8f407e7657'],
                           ['pti/case3.raw', '10dcfe07f4f78240e745c45bef9072ce3ea74c8e453c09e7c82005194b6013ed'],
                           ['pti/case30.raw', '0bf896e726616e119f64d3005b1c3e6ba96a9493d5e0bce96871582db377514e'],
                           ['pti/case4_3wtf_vnom0_cw2.raw',
                            'e1aefe3b9be64768186e0d0097ee6777de0c2bf6be5354276a15fb1c5c60eb11'],
                           ['pti/case4_3wtf_vnom0_cw3.raw',
                            '9583c155c5976580034dc9bfc766c8febe20faf410123ac7606a22f173377816'],
                           ['pti/case5_alc.raw',
                            '7341df95e34eb40a0cf2ebfad9246d1fbe885713d3d1535db90ca4fafa877234'],
                           ['pti/case5.raw', '51c704b3f1d9313610ea84b967b0c36d9a8ea363ef449ac3ee134aa51cbf6062'],
                           ['pti/case7_tplgy.raw',
                            '40a6835ea5df93cc2fd5075a2911562440e96de686dc1a71861a8cd3284574fe'],
                           ['pti/case73.raw', 'cae09452d136350eb5ad83661f3622fee4d83fd91b26cb7b26869a032c4d78e6'],
                           ['pti/frankenstein_00_2.raw',
                            '0fe393c1dc0dac159786af2294f4b91a3d540c874a60fb854608ab92720238a5'],
                           ['pti/frankenstein_00.raw',
                            '903df2df52da287430f67097df637ac5b1e7eb345dad9161733a6badaded1d8b'],
                           ['pti/frankenstein_20.raw',
                            'ecd841ad69320a504fa0ee4dfc95e8ed13bddb408b8504c75c1bc827b05a2caa'],
                           ['pti/frankenstein_70.raw',
                            'd82a561a28a80f078f794d5a1fc10b98aaa544a14f53c41e8c7bce1fb0c6877e'],
                           ['pti/parser_test_a.raw',
                            'c5f7c294b36b61cf007606d37b23ef1e2de5c43b7f43e8774c62e3a5de8fb577'],
                           ['pti/parser_test_b.raw',
                            'c5bd92c8add745c43ac04732b68033dee72eb98ba3a5918d0984d6f7ee4bcf39'],
                           ['pti/parser_test_c.raw',
                            '8920d0f32105c5f380e8568f68dc7b8fb5e61eb3637412bbcf62c2fe07126c28'],
                           ['pti/parser_test_d.raw',
                            'b9d1988f8d90b20a4d240a78ad8d951f01c472a1a5dd7a52b59701aafdb71196'],
                           ['pti/parser_test_defaults.raw',
                            'a0a79eb9726dbed612daf7b2485d8fd9416b2c28deaae7ffa0fd961120fa764f'],
                           ['pti/parser_test_e.raw',
                            '027a854915a131b1d5729b14f1a8f08c09e6977d9c9fbf931f1d231eb29015e5'],
                           ['pti/parser_test_f.raw',
                            '8fec8d1960e53f10b02e5b799f8086b4b3412926f46b80e65e142023120d8539'],
                           ['pti/parser_test_g.raw',
                            'db8a6fff575e76e44acff851d261b7b27647797689e6821d0a3ae2cdebb2b3a7'],
                           ['pti/parser_test_h.raw',
                            'dc3b3cc9b139b2b41deefa9692e4f0cb494af12410ce03194c93dd793f14c6ac'],
                           ['pti/parser_test_i.raw',
                            '33d2d65d24dc2e32df5dc6b68b3e597f5fe6043b9c0d6c72294b9231ef758f5e'],
                           ['pti/parser_test_j.raw',
                            'b6d1e365d6369ce7c4177b049d55251627cd0b640cb721a9e992c2ef7fe88eb7'],
                           ['pti/parser_test_k.raw',
                            '4da917fce50987a229f6c19a0c632e1be5d95527da07b48470a6897c0b82950e'],
                           ['pti/parser_test_l.raw',
                            '830da0f1ddfea53b97a1c12beb503b90511a5d0a9ea48260518fd5109f7ba488'],
                           ['pti/three_winding_mag_test.raw',
                            'be202fc2922ba455eeefee4600df5adaf8d113bef108c1a9bc082bd6addb36ba'],
                           ['pti/three_winding_test_2.raw',
                            'f854bd8b5bf3733cde5101208e5034d8f3d772d4be4ed16e56f0ab2b9e0b7e28'],
                           ['pti/three_winding_test.raw',
                            'ed5784f920edf54ffa31c6aa9728fd8e59b6d5d644a821d4b84ab43d914a4bda'],
                           ['pti/two_winding_mag_test.raw',
                            '7ba248cb7bf7d6a50bdd9237ad08e40822a476756d40c14c744d6da223897bd4'],
                           ['pti/two-terminal-hvdc_test.raw',
                            'ab0f57b660c1d9b12976685bfa8506f56f441f4647fdbc05aa853e0bdb0df5f8'],
                           ['pti/vsc-hvdc_test.raw',
                            'ad4a00a2a22468e985472f189eea45cd0e04fac95ab16d974c067eb50c250521'],
                           ['matpower/case14.m',
                            '85e4969b9e7dcbe62689819dce8fa8a2dd8c7d5bb489de9323a28694e42c0090'],
                           ['matpower/case24.m',
                            'da01cf18b8c23a6ddc121d18303494c1cf757c0ebc9012c604d86dea4a3e2aa4'],
                           ['matpower/case3.m', 'd2173e913ab554dd4fe6cfdcf17bcc5d3f882b769bcdfc37470cb273f0df507b'],
                           ['matpower/case30.m',
                            '1cc475ce21a2741605ce6610fefbbb40971bb9ce5e47893a879b47cef51bb019'],
                           ['matpower/case5.m', '1415fed30ae24df9d1a56773d3106e0b9dcd0536803f1907bed77b86370e1ee5'],
                           ['matpower/case7_tplgy.m',
                            '9bc7d39c23b7c3d18a4d37e4d5159b902e54ff2b97615196e7a7bfdce00c3516'],
                           ['matpower/frankenstein_00.m',
                            '1d585f2d57780286dc0310d7f9a8f689b5220f8a8fd81268750ba8d977b17e6c']],
                 'url_base': 'https://raw.githubusercontent.com/lanl-ansi/PowerModels.jl/v0.21.7/test/data/'},
 'veragrid': {'files': [['IEEE_14_v35_3_nudox_1_hvdc_desf_rates_fs_ss.raw',
                         '47bb6600da5617f0fe8ce540af53eb5549452f5932a5007c1ccbee66cddae493'],
                        ['IEEE_14_v35_3_nudox_1_hvdc_substations_x_desf.raw',
                         '8913572e1f706d01a9fe33ed5dea58eaba9a307b0fe2feee65a7f040ef5b6098'],
                        ['IEEE_14_v35_3_nudox.raw',
                         'b219522f04a0d8b3acadb477b9c92b36a697cbf253b53be88bc25a22574e19ae']],
              'url_base': 'https://raw.githubusercontent.com/SanPen/VeraGrid/21ee92029028ebd78f4124c61eec0e6b557c2f8c/src/tests/data/grids/RAW/'}}
CGMES = {'cgmes3-microgrid-bd': {'files': [['20171002T0930Z_ENTSO-E_EQ_BD_2.xml',
                                    '58e52de8c5e3b371da61dec50e3780476a8ca6be2e035636e877bb1170461b78']],
                         'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-microgrid-be': {'files': [['20210325T1530Z_1D_BE_EQ_001.xml',
                                    '39304e7d67dae0f628142bfdd387fa93f32fc3f98febf77053f23951a196b476'],
                                   ['20210325T1530Z_1D_BE_GL_001.xml',
                                    '84dbc357ae1c6e936bd537516208b2ad5cba19364e9c325b7ac0ce6ab3acad5f'],
                                   ['20210325T1530Z_1D_BE_SSH_001.xml',
                                    'b1a138764df823c8ffc038e89ba442383b0299dd75a3795a81e6a380d2fa21a9'],
                                   ['20210325T1530Z_1D_BE_SV_001.xml',
                                    '9c5596d07ea4a79886d0311d5fe69df19179e30453e1b50785d6563d92d7bbba'],
                                   ['20210325T1530Z_1D_BE_TP_001.xml',
                                    'f660e27f1b5868260af997ce6ce1eed8408150b10f2dd107fa0f9d3367aeef13']],
                         'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-microgrid-nl': {'files': [['20210325T1530Z_1D_NL_EQ_001.xml',
                                    '478f65cbc1cdd7bd4d428f29b26b943b468a30dc8777bc47e8dd2bb1ba9a8ebc'],
                                   ['20210325T1530Z_1D_NL_GL_001.xml',
                                    'b8106f9b1b6f130748989ac1bc56f2cbac1bd4381654f3093838f96b509a4cc9'],
                                   ['20210325T1530Z_1D_NL_SSH_001.xml',
                                    '95b0b02b3e337150a5312aa847a09a046b65892fdc206099cc785c178ad81857'],
                                   ['20210325T1530Z_1D_NL_SV_001.xml',
                                    '7fd94dfe21c84c7e68b9a958db336a6066acf7db90c4a175d8e9c0b2fcc0df3c'],
                                   ['20210325T1530Z_1D_NL_TP_001.xml',
                                    '8ecbce80fe541e6e176bd900361ac681e6d73abe016389672a553c32a1396ac6']],
                         'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-minigrid': {'files': [['MiniGrid_EQ.xml',
                                '3f63171be2b56f3f8df341db6faab2be47925fd2e544d64b7abf8bb0d463f07a'],
                               ['MiniGrid_EQBD.xml',
                                '0c6c578777be5c04b6bcf7833b9a1a2702a9eea90067331f2c6af514a3fb98a3'],
                               ['MiniGrid_SSH.xml',
                                'f543d8f3df3bdf60b17a8a7ef7ca55543b90c66d9b2eb97475613a20d4bb7f7b'],
                               ['MiniGrid_SV.xml',
                                '690e3bfcef606552d079adc1bd4cfcae9cbd98793a5facfad79a80a70c1eb65d'],
                               ['MiniGrid_TP.xml',
                                'ab21f01fc3fdce50ca6075c11da2ae6c2c7e7015c868c0b57b8ba6536ebfbc0e']],
                     'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-powerflow': {'files': [['PowerFlow_EQ.xml',
                                 '0238b18174659aa2259063c8c8e05f4be8d59b42a69525697af83a756b781977'],
                                ['PowerFlow_SSH.xml',
                                 '9d0a825078dd7471e4325c5c5fd853b3dd8e9e960741381e17340c27153615a7'],
                                ['PowerFlow_SV.xml',
                                 '33a725eb49c53e8f5b8c93017ccf3fb366f1b1e9b70ba88b107658db9cafdab7'],
                                ['PowerFlow_TP.xml',
                                 '190e3428f50e507c80ee05077bd6a29eb86f10638a2863a1ccd48e21ad86f705']],
                      'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-pst-Type1': {'files': [['PST_Type1_EQ.xml',
                                 '0f31a24dbb4ff412b7cdaec0a607b03297bce45f6bdc8da8b81e84c6e26006e3'],
                                ['PST_Type1_SSH.xml',
                                 '691516d0f6191ac66425d19f696f2d38e420792cc9325230d0c96fb373b1255f'],
                                ['PST_Type1_SV.xml',
                                 '85b81ce608ea4f2b031bc82f40ba19d72bcb88635e4a252d58018164262f91ad'],
                                ['PST_Type1_TP.xml',
                                 '56d4b70c2606a91681afa1a153d506dd0c691ae5a8ce3fd6223d34ef06c1751a']],
                      'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-pst-Type2': {'files': [['PST_Type2_EQ.xml',
                                 '109aa903bafe6f407ab04b5da3ebd1e81973447e3d5b52f43c86d332253c5eb0'],
                                ['PST_Type2_SSH.xml',
                                 'e9c23b90cdbe50e6523d16025e0e4a7b90be6dd3d04f899ac26681140f7d8f8e'],
                                ['PST_Type2_SV.xml',
                                 '42d53e87d8c79fa9e6cb40db90889b91b74447a89e6b8b20105cdb51e8fa8e91'],
                                ['PST_Type2_TP.xml',
                                 'f2b9326712a2fbc7b1fa59716a3483f0088cc95abf1fd1449b290a634669289b']],
                      'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-pst-Type3': {'files': [['PST_Type3_EQ.xml',
                                 '6356057333c73ea4f8c11be83f751b851355396edd665777b721dbadef4b82d8'],
                                ['PST_Type3_SSH.xml',
                                 'e7053f5cb2f30080cdccc11c4603f35605a32aa176fb8f0276118262b870dff0'],
                                ['PST_Type3_SV.xml',
                                 'b2ecb98ab5d975e94b875d4a224f1390773d6222bec12df5ba4bdb44236eb121'],
                                ['PST_Type3_TP.xml',
                                 '568b9462a959ec6bbfeb67bd3e7f4604ce8b34a8fd7559266b3d15513b2e22f0']],
                      'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-realgrid': {'files': [['RealGrid_EQ.xml',
                                'a391c298a3137b015fd4fd56b52bc93af60861ec97e0fcd14588094257f951af'],
                               ['RealGrid_SSH.xml',
                                'd25cc9a278acd3393ab446875301bb0381a75ab8e693b7850e59cd5bbeb07309'],
                               ['RealGrid_SV.xml',
                                '31ee8c598bb7bea59553135ea6410db3fa56420c46f61740fff97214885c0e17'],
                               ['RealGrid_TP.xml',
                                '0dbcd4f674de451a86636c19a36b642a52d7870aaf5ed48bed429a528721fc66']],
                     'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'cgmes3-smallgrid': {'files': [['SmallGrid_EQ.xml',
                                 '0fc337d61c76c6e421cda643ec1e4a892be0e4c38cbf4d633f8d4b70ab28774e'],
                                ['SmallGrid_EQBD.xml',
                                 '79504cb6e3c279f23a121d1b73e3a0a463654297d3bb0b8697476d6f8e17361b'],
                                ['SmallGrid_GL.xml',
                                 '181b8005652aa4eb6969e9a7696cb5bb50742da8723c77d9487c6fc6babb1c46'],
                                ['SmallGrid_SSH.xml',
                                 '995ff708ad3c8b0f993ef2f1f84bc3f7ec708be3408a441186b277a14e946f94'],
                                ['SmallGrid_SV.xml',
                                 '399678ccd6ec67ec89cdbe8cf1e0aaa913daea5d26e4171218ab99882df18ce7'],
                                ['SmallGrid_TP.xml',
                                 '52b3c5b5162dc32743c98ea6d06d1b7f3a722e29a624a9774c6e26490e18b2cc']],
                      'source': 'CGMES_ConformityAssessmentScheme_TestConfigurations_v3-0-3.zip'},
 'fullgrid-v2': {'files': [['CGMES_v2.4.15_FullGridTestConfiguration_BB_BE_v1.zip',
                            '7c4a41104f52cb6912718f7f522742e55fb4a5bd54bdb4eb29f33f5c66e907b9'],
                           ['CGMES_v2.4.15_FullGridTestConfiguration_BD_v1.zip',
                            '0b0dfe63b5e07e555a1890b9b4be91a3dfcf5c9139891b42576f3c3eda020aa7'],
                           ['CGMES_v2.4.15_FullGridTestConfiguration_NB_BE_v3.zip',
                            'bcd33671d0da9b305e657ea7ab771fdc51907d40c51bffbd49bb083b176badf1']],
                 'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'},
 'fullgrid-v3': {'files': [['CGMES_v3.0_FullGrid-Merged_v3.0.2.zip',
                            '6d2525a80177a9085ef6fde0621b91c33145bcbb4228aa9e2400365913f48b23']],
                 'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'},
 'microgrid-bc-BE': {'files': [['CGMES_v2.4.15_MicroGridTestConfiguration_BC_BE_v2.zip',
                                '81f6c0d8f3b0a72939515ad28230c63f8a8640c188f79f0b4091c5aba7e60381']],
                     'source': 'CGMES_v2.4.15_TestConfigurations_v4.0.3.zip'},
 'microgrid-bc-NL': {'files': [['CGMES_v2.4.15_MicroGridTestConfiguration_BC_NL_v2.zip',
                                '94ff64fffed62907cce9592eb85a6ef68eac738692319b4bb276ec17c7c4c749']],
                     'source': 'CGMES_v2.4.15_TestConfigurations_v4.0.3.zip'},
 'microgrid-bd': {'files': [['CGMES_v2.4.15_MicroGridTestConfiguration_BD_v2.zip',
                             '81d13c752fefc35dc908fb136d3eb2d26a7324473f3cac2e100f808399e80caa']],
                  'source': 'CGMES_v2.4.15_TestConfigurations_v4.0.3.zip'},
 'microgrid-t4': {'files': [['CGMES_v2.4.15_MicroGridTestConfiguration_T4_BE_NB_Complete_v2.zip',
                             '2017363d232386cc60347b7d37abac80190de02544cfa6ec88642f537626d2b9']],
                  'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'},
 'minigrid-t1': {'files': [['CGMES_v2.4.15_MiniGridTestConfiguration_T1_Complete_v3.zip',
                            '27a55654fa98ae468397fe3e29bf91550145a3d139d38a0d4d9d9f6b10b4e77f']],
                 'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'},
 'realgrid': {'files': [['CGMES_v2.4.15_RealGridTestConfiguration_v2.zip',
                         '960025ef0f4aba40b6989c8c61736d551062a6d042d20a9089dbc0224eb7e100']],
              'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'},
 'smallgrid': {'files': [['CGMES_v2.4.15_SmallGridTestConfiguration_BaseCase_Complete_v3.0.0.zip',
                          '015355b3dcb22eed26286679bf9094746817f6fa12e2a4d8e237a3fd812a43bb'],
                         ['CGMES_v2.4.15_SmallGridTestConfiguration_Boundary_v3.0.0.zip',
                          '130b098ea3c2d17675323ccdf70ea1bfab91ae5982de76b13458536abfd51938']],
               'source': 'https://raw.githubusercontent.com/e2nIEE/pandapower/develop/pandapower/test/test_files/example_cim/'}}

PYPSA = {'scigrid-de': {'files': [['buses.csv', '01e5a8aa3649526bc17eac8ae28922d691f8b140ea5c36ea883e76b4380c45f8'],
                          ['carriers.csv', '9fc4219d5da2dc92d35c10c0920102273d4d57ce163dc0be1740a97fb0cf7449'],
                          ['generators-p_max_pu.csv',
                           'a4611809b9813307ff100239f4991f9a0aaf5dfbed022c90cbb9aff6d3e5f90a'],
                          ['generators.csv', '1e7b2cb4244066f6a4a5436bc7578ac683043b448f4cdd7f037a3e115f0d6b2f'],
                          ['investment_periods.csv',
                           '29cce6bc736de708571a793b8f3aa76256acfc5780c0a10aafbee44fbc8a38be'],
                          ['lines.csv', '72f882200b18d470ff3b95de3ec2a894b6deee2b587c19ffdad50999a7d2d0c9'],
                          ['loads-p_set.csv', 'e9f55e92b9d02f01fb3ae631dfc07bf2532b633b85a4a2df8520fa7d7f7bcb05'],
                          ['loads.csv', '55bbfef3b64b92afe55309036a0c477a5740eac5589a23cd3f30e1e69ef6906b'],
                          ['network.csv', '557e06b6b11dbc30a205524adc5f011660b414794de61bfd324dc9f0e0714241'],
                          ['snapshots.csv', '36adab45819f069c54b3d1bf12eeda4bd31802129074b4718269ddc46614ecbd'],
                          ['storage_units.csv', '45bfc844652f1f265abde8aaedc899982e57ceda2c729c9df2853b9347f41b6b'],
                          ['transformers.csv', 'd14eee9becd2d91a88c336dc2148f17785a13c1f725b70e524fe29273106101c']],
                'url_base': 'https://raw.githubusercontent.com/PyPSA/PyPSA/v1.2.4/examples/networks/scigrid-de/scigrid-de/'}}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "chatlmp-fetch/0.1"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def put(dest: Path, data: bytes, want: str) -> None:
    if sha256(data) != want:
        raise SystemExit(f"checksum mismatch for {dest.name}: {sha256(data)} != {want}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def have(dest: Path, want: str) -> bool:
    return dest.is_file() and sha256(dest.read_bytes()) == want


def psse() -> None:
    for src, spec in PSSE.items():
        d = DATA / "cases" / "psse-tests" / src
        missing = [(n, h) for n, h in spec["files"] if not have(d / n, h)]
        if not missing:
            continue
        for name, h in missing:
            put(d / name, get(spec["url_base"] + name), h)
        (d / "SOURCE.txt").write_text(f"url_base={spec['url_base']}\nfiles (sha256  name):\n"
                                      + "".join(f"{h}  {n}\n" for n, h in spec["files"]))
        print("psse-tests/" + src, len(spec["files"]), "files")


def pypsa() -> None:
    for name, spec in PYPSA.items():
        d = DATA / "cases" / "pypsa-examples" / name
        missing = [(n, h) for n, h in spec["files"] if not have(d / n, h)]
        if not missing:
            continue
        for n, h in missing:
            put(d / n, get(spec["url_base"] + n), h)
        (d / "SOURCE.txt").write_text(f"url_base={spec['url_base']}\nfiles (sha256  name):\n"
                                      + "".join(f"{h}  {n}\n" for n, h in spec["files"]))
        print("pypsa-examples/" + name, len(spec["files"]), "files")


def _members(z: zipfile.ZipFile):
    """Every file in a zip, descending into nested zips: (basename, bytes)."""
    for info in z.infolist():
        if info.is_dir():
            continue
        data = z.read(info)
        yield info.filename.rsplit("/", 1)[-1], data
        if info.filename.lower().endswith(".zip"):
            yield from _members(zipfile.ZipFile(io.BytesIO(data)))


def cgmes() -> None:
    official = DATA / "cases" / "cgmes" / "_entsoe-official"
    index: dict[str, bytes] = {}
    for name, h in OFFICIAL.items():
        if not have(official / name, h):
            put(official / name, get(ENTSOE + name), h)
    for model, spec in CGMES.items():
        d = DATA / "cases" / "cgmes" / model
        missing = [(n, h) for n, h in spec["files"] if not have(d / n, h)]
        if not missing:
            continue
        src = spec["source"]
        if src in OFFICIAL:
            if not index:
                for pkg in OFFICIAL:
                    for base, data in _members(zipfile.ZipFile(official / pkg)):
                        index.setdefault(sha256(data), data)
            for n, h in missing:
                if h not in index:
                    raise SystemExit(f"{model}/{n} not found in the official packages")
                put(d / n, index[h], h)
        else:
            for n, h in missing:
                put(d / n, get(src + n), h)
        (d / "SOURCE.txt").write_text(f"{model}: from {src}\nfiles (sha256  name):\n"
                                      + "".join(f"{h}  {n}\n" for n, h in spec["files"]))
        print("cgmes/" + model, len(spec["files"]), "files")


if __name__ == "__main__":
    what = sys.argv[1:] or ["psse", "cgmes", "pypsa"]
    for w in what:
        {"psse": psse, "cgmes": cgmes, "pypsa": pypsa}[w]()
