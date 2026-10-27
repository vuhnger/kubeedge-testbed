# Changelog

## [0.11.2](https://github.com/vuhnger/kubeedge-testbed/compare/v0.11.1...v0.11.2) (2026-10-27)


### Bug Fixes

* **ansible:** let the k3s API server dial KubeEdge stream ports directly ([#131](https://github.com/vuhnger/kubeedge-testbed/issues/131)) ([2b4cf95](https://github.com/vuhnger/kubeedge-testbed/commit/2b4cf956752f5e15528d3e54236dbf2095f2675f))
* **ansible:** stop reporting and restarting unchanged edge nodes on every provision ([#132](https://github.com/vuhnger/kubeedge-testbed/issues/132)) ([ee749ec](https://github.com/vuhnger/kubeedge-testbed/commit/ee749eca5ed9aa207a4c2e6160f4d1c5c5238995))
* **edge:** cap the sampler spools before they fill the root filesystem ([#126](https://github.com/vuhnger/kubeedge-testbed/issues/126)) ([5d133a2](https://github.com/vuhnger/kubeedge-testbed/commit/5d133a2fcd21e85dd8af9ef770bb960e2a2fc74b))
* **edge:** open a spool read-only so the cap never creates a symlink target ([#128](https://github.com/vuhnger/kubeedge-testbed/issues/128)) ([911f9ee](https://github.com/vuhnger/kubeedge-testbed/commit/911f9ee37f4f4db705f342e60f6a9788401aa653))
* **exp:** keep the collector on the released edge-metrics-collector image until the next promote ([#146](https://github.com/vuhnger/kubeedge-testbed/issues/146)) ([29ff666](https://github.com/vuhnger/kubeedge-testbed/commit/29ff666c90afb3d7af9f53c53651a4fae713f6ca))
* **exp:** restore the env vars the released 0.11.1 binaries read until the next promote ([#147](https://github.com/vuhnger/kubeedge-testbed/issues/147)) ([0cc42d5](https://github.com/vuhnger/kubeedge-testbed/commit/0cc42d5f935ab2d1a3d9b133b55100f92f0d6e4c))
* **netem:** restore deadlines the warden cannot trust instead of dropping them ([#130](https://github.com/vuhnger/kubeedge-testbed/issues/130)) ([dc13855](https://github.com/vuhnger/kubeedge-testbed/commit/dc138554a35449f4bd7d176e9f7b2360cf908754))
* **orchestrator:** empty the edge spools when a run starts ([#129](https://github.com/vuhnger/kubeedge-testbed/issues/129)) ([153b6f7](https://github.com/vuhnger/kubeedge-testbed/commit/153b6f7f047cfa796f4e9f07f752f23affa923a3))
* restore ruff and gofmt formatting after the walkthrough comments ([#134](https://github.com/vuhnger/kubeedge-testbed/issues/134)) ([c2f2c24](https://github.com/vuhnger/kubeedge-testbed/commit/c2f2c2436038f5b307c385fd8e9ebeed318eea92))

## [0.11.1](https://github.com/vuhnger/kubeedge-testbed/compare/v0.11.0...v0.11.1) (2026-10-13)


### Bug Fixes

* **metrics:** let the root state sampler write its spool ([#122](https://github.com/vuhnger/kubeedge-testbed/issues/122)) ([20de26e](https://github.com/vuhnger/kubeedge-testbed/commit/20de26ea336e0d54c31bc24b24e08958a9ef523a)), closes [#118](https://github.com/vuhnger/kubeedge-testbed/issues/118)
* **orchestrator:** record the partition window the node stamped ([#123](https://github.com/vuhnger/kubeedge-testbed/issues/123)) ([50e91ab](https://github.com/vuhnger/kubeedge-testbed/commit/50e91abb55e41cc88301c38113a59ac27b460657))

## [0.11.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.10.0...v0.11.0) (2026-09-07)


### Features

* **analysis:** derive reconnect-to-correct and the attribution ladder ([#119](https://github.com/vuhnger/kubeedge-testbed/issues/119)) ([d0cf754](https://github.com/vuhnger/kubeedge-testbed/commit/d0cf754246c5c8a583e079abd8f55f45c7f443a5))
* **experiments:** add probe partition and pod-churn plans ([#115](https://github.com/vuhnger/kubeedge-testbed/issues/115)) ([693a9ce](https://github.com/vuhnger/kubeedge-testbed/commit/693a9ceb5e03d27315b939477eaae2c5180f724a))
* **observability:** provision experiment dashboard and grafana access script ([#84](https://github.com/vuhnger/kubeedge-testbed/issues/84)) ([6b6afa9](https://github.com/vuhnger/kubeedge-testbed/commit/6b6afa994746f3c3f48bfdaf5782df3c8fcfd5a6))
* **orchestrator:** churn the receiver pod and stamp recovery when its replacement is ready ([#92](https://github.com/vuhnger/kubeedge-testbed/issues/92)) ([14b81b1](https://github.com/vuhnger/kubeedge-testbed/commit/14b81b13fa2dbcda047271d1ff5df6a3d902d29a))
* **orchestrator:** cycles run through disruptors and runs record their arm ([#90](https://github.com/vuhnger/kubeedge-testbed/issues/90)) ([b8cfabe](https://github.com/vuhnger/kubeedge-testbed/commit/b8cfabe5cdaa4542120565e0f57f488f64a4246e))
* **orchestrator:** drive the probe and collect the convergence spool ([#116](https://github.com/vuhnger/kubeedge-testbed/issues/116)) ([bc369bf](https://github.com/vuhnger/kubeedge-testbed/commit/bc369bf82b4340b9be3e420126e080340d01b8e7))
* **orchestrator:** ingest the probe and convergence spools ([#113](https://github.com/vuhnger/kubeedge-testbed/issues/113)) ([4ff48ac](https://github.com/vuhnger/kubeedge-testbed/commit/4ff48ac308198170f04c636254e7c822ef1cac10))
* **orchestrator:** plans declare an arm, a traffic kind and a cycle kind ([#86](https://github.com/vuhnger/kubeedge-testbed/issues/86)) ([736f17e](https://github.com/vuhnger/kubeedge-testbed/commit/736f17e8cb79e778c033fb587b68bae85febb860))
* **orchestrator:** refuse a run whose arm does not match the cluster ([#88](https://github.com/vuhnger/kubeedge-testbed/issues/88)) ([427e9d6](https://github.com/vuhnger/kubeedge-testbed/commit/427e9d6c2ac2e448d7cc734693e4ba62492ea3bb))
* **orchestrator:** run idle plans without traffic and still collect cost ([#93](https://github.com/vuhnger/kubeedge-testbed/issues/93)) ([d34f3cc](https://github.com/vuhnger/kubeedge-testbed/commit/d34f3ccb6197ed628423195326c3685a671ce7b1))
* **service-probe:** add probe, echo and state sampler module ([#89](https://github.com/vuhnger/kubeedge-testbed/issues/89)) ([461518f](https://github.com/vuhnger/kubeedge-testbed/commit/461518fc04944b952c7b6e098a82222dea6476f1))
* **testbed:** the topology declares the arm and the generator renders the overlays for it ([#94](https://github.com/vuhnger/kubeedge-testbed/issues/94)) ([afe6707](https://github.com/vuhnger/kubeedge-testbed/commit/afe67074ad13ef35d9f159c3c9f0ef57fcc23a65))
* **traffic:** drive TCP flows and keep protocols apart in the analysis ([#91](https://github.com/vuhnger/kubeedge-testbed/issues/91)) ([61b383f](https://github.com/vuhnger/kubeedge-testbed/commit/61b383f0b852958c6ae0807a0e3b06948e9b4ea1))
* **workloads:** deploy the echo, probe and state sampler ([#114](https://github.com/vuhnger/kubeedge-testbed/issues/114)) ([07952e8](https://github.com/vuhnger/kubeedge-testbed/commit/07952e8ac56df1506124920fae01efe5dcb020f7))


### Bug Fixes

* **ci:** promote to exp from the release run itself ([#82](https://github.com/vuhnger/kubeedge-testbed/issues/82)) ([43607d0](https://github.com/vuhnger/kubeedge-testbed/commit/43607d0519d7c361125ed17fcea72f8eb41baa66))
* **orchestrator:** copy only the metrics spooled during the run ([#112](https://github.com/vuhnger/kubeedge-testbed/issues/112)) ([2cbfd8b](https://github.com/vuhnger/kubeedge-testbed/commit/2cbfd8b25236b4696c50786644770b24de53fa46))
* **orchestrator:** reach the cloud node without jumping through itself ([#111](https://github.com/vuhnger/kubeedge-testbed/issues/111)) ([2b52df0](https://github.com/vuhnger/kubeedge-testbed/commit/2b52df0f83d8750c4b079b0aef96074bef1108a3))
* **service-probe:** take the echo socket deadline from the system clock ([#95](https://github.com/vuhnger/kubeedge-testbed/issues/95)) ([c36903b](https://github.com/vuhnger/kubeedge-testbed/commit/c36903bdfbdccc8c5242c16f394b68d4ae4c1ea8))
* **workloads:** pin service-probe to the sha that actually built it ([#117](https://github.com/vuhnger/kubeedge-testbed/issues/117)) ([03adb7e](https://github.com/vuhnger/kubeedge-testbed/commit/03adb7e417810739dc5a9c3f9c02846d77de0d47))

## [0.10.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.9.0...v0.10.0) (2026-08-25)


### Features

* **figures:** give the node series distinct hues ([#68](https://github.com/vuhnger/kubeedge-testbed/issues/68)) ([c6a9b8b](https://github.com/vuhnger/kubeedge-testbed/commit/c6a9b8b353e3b59b4c6a6577e60ef65d862f16ae))
* **figures:** vendor Outfit and JetBrains Mono, drop SciencePlots ([#70](https://github.com/vuhnger/kubeedge-testbed/issues/70)) ([415859a](https://github.com/vuhnger/kubeedge-testbed/commit/415859a65d4b6243c128123f3e16ea4ddede3381))


### Bug Fixes

* **figures:** empty the destination before regenerating ([#72](https://github.com/vuhnger/kubeedge-testbed/issues/72)) ([23406fc](https://github.com/vuhnger/kubeedge-testbed/commit/23406fc4e9c4474822d76131fddfa16115707c49))
* **figures:** give every number on a figure its unit ([#71](https://github.com/vuhnger/kubeedge-testbed/issues/71)) ([aa241ba](https://github.com/vuhnger/kubeedge-testbed/commit/aa241ba217d8ca649b89144881f158dad1c2ced1))
* **measurements:** act on the measurement audit ([#73](https://github.com/vuhnger/kubeedge-testbed/issues/73)) ([b1eaad5](https://github.com/vuhnger/kubeedge-testbed/commit/b1eaad5047cde98f675fb2264629adad75913c97))

## [0.9.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.8.0...v0.9.0) (2026-08-25)


### Features

* **experiments:** give the exp plan a baseline span ([#59](https://github.com/vuhnger/kubeedge-testbed/issues/59)) ([221ffc3](https://github.com/vuhnger/kubeedge-testbed/commit/221ffc34d2d38eb8842db41b6c79a990264ec714))
* **inventory:** name the environment the footprint was measured in ([#58](https://github.com/vuhnger/kubeedge-testbed/issues/58)) ([a08f9fc](https://github.com/vuhnger/kubeedge-testbed/commit/a08f9fca74ac325d62ef811641cc9c903938ca85))


### Bug Fixes

* **ansible:** label the nodes before proving the stream tunnel ([#63](https://github.com/vuhnger/kubeedge-testbed/issues/63)) ([facd1fa](https://github.com/vuhnger/kubeedge-testbed/commit/facd1fae05c90e90259f63cc1a812599c65808a4))
* **ansible:** wait for CloudCore to issue the join token ([#61](https://github.com/vuhnger/kubeedge-testbed/issues/61)) ([b5b860b](https://github.com/vuhnger/kubeedge-testbed/commit/b5b860bfd4c3240a5d309d1286a947b8e7cba3ed))
* **edgemesh:** refuse to render an agent config without a relay node ([#64](https://github.com/vuhnger/kubeedge-testbed/issues/64)) ([3153b27](https://github.com/vuhnger/kubeedge-testbed/commit/3153b27b05f472a71635baa1e9e67f2dd04853f8))
* **figures:** scale the installation figures by row, not by bar ([#56](https://github.com/vuhnger/kubeedge-testbed/issues/56)) ([4cd4452](https://github.com/vuhnger/kubeedge-testbed/commit/4cd4452d61c22fc580c20bc0da64d8582f71b52f))
* **mgen:** take the traffic duration from the plan, not the script ([#67](https://github.com/vuhnger/kubeedge-testbed/issues/67)) ([43c2077](https://github.com/vuhnger/kubeedge-testbed/commit/43c20774fe1a335c5e78048947a2045b3125f5b5))
* **terraform:** default the management ranges to the campus networks ([#65](https://github.com/vuhnger/kubeedge-testbed/issues/65)) ([682cbe3](https://github.com/vuhnger/kubeedge-testbed/commit/682cbe3d7dbe71cad2f662da6e0bfcdbeb359a74))
* **terraform:** restrict SSH and the cluster API to named ranges ([#60](https://github.com/vuhnger/kubeedge-testbed/issues/60)) ([4f522bf](https://github.com/vuhnger/kubeedge-testbed/commit/4f522bf183e9f7c80ee601942cc0a54dcd7addf8))

## [0.8.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.7.1...v0.8.0) (2026-08-25)


### Features

* **collector:** break memory down by program ([#53](https://github.com/vuhnger/kubeedge-testbed/issues/53)) ([7f4b4f6](https://github.com/vuhnger/kubeedge-testbed/commit/7f4b4f6cc95359d1a9fdc541597b11c5cc028a5a))
* **inventory:** break storage down by component and image ([#55](https://github.com/vuhnger/kubeedge-testbed/issues/55)) ([0f94eea](https://github.com/vuhnger/kubeedge-testbed/commit/0f94eeab53d26cd0fc1bbcfb6609be7b0b324606))

## [0.7.1](https://github.com/vuhnger/kubeedge-testbed/compare/v0.7.0...v0.7.1) (2026-08-25)


### Bug Fixes

* **analysis:** say that the storage slope belongs to the traffic generator ([#51](https://github.com/vuhnger/kubeedge-testbed/issues/51)) ([a20d1ac](https://github.com/vuhnger/kubeedge-testbed/commit/a20d1ac68ce3b848b9282165823b9d0ce664c36d))

## [0.7.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.6.0...v0.7.0) (2026-08-25)


### Features

* **collector:** measure the storage the edge nodes are using ([#49](https://github.com/vuhnger/kubeedge-testbed/issues/49)) ([94b23a0](https://github.com/vuhnger/kubeedge-testbed/commit/94b23a0560abaa29627d6da194ec9c2baf38cd1f))
* **diagram:** draw the cluster and the promotion pipeline as figures ([#47](https://github.com/vuhnger/kubeedge-testbed/issues/47)) ([88a64a8](https://github.com/vuhnger/kubeedge-testbed/commit/88a64a8e5890c52d2d8f5aa08a61aca279da29e5))


### Bug Fixes

* **runner:** refuse a run whose sender stopped partway through ([#50](https://github.com/vuhnger/kubeedge-testbed/issues/50)) ([e19e420](https://github.com/vuhnger/kubeedge-testbed/commit/e19e4205532cffcfd858013d9722a42fc4b66299))

## [0.6.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.5.0...v0.6.0) (2026-08-25)


### Features

* publication figure style and a cluster diagram from the topology ([#45](https://github.com/vuhnger/kubeedge-testbed/issues/45)) ([6ac9f21](https://github.com/vuhnger/kubeedge-testbed/commit/6ac9f2170d7d5f71e3c20b1e5dd972281664d835))

## [0.5.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.4.0...v0.5.0) (2026-08-25)


### Features

* **analysis:** collect the node cost and plot the figures ([#40](https://github.com/vuhnger/kubeedge-testbed/issues/40)) ([829737c](https://github.com/vuhnger/kubeedge-testbed/commit/829737c0effd2b18f210ad06fcfe963865b481ac))
* **figures:** caption every figure and write the context beside them ([#43](https://github.com/vuhnger/kubeedge-testbed/issues/43)) ([d5f0d40](https://github.com/vuhnger/kubeedge-testbed/commit/d5f0d408f490dfd184019d7d9c571963cff5c993))


### Bug Fixes

* **figures:** label both axes and explain every colour in a legend ([#42](https://github.com/vuhnger/kubeedge-testbed/issues/42)) ([56f346f](https://github.com/vuhnger/kubeedge-testbed/commit/56f346f5e3bbdf8c3560cb6350f1164f57de5c73))

## [0.4.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.3.1...v0.4.0) (2026-08-25)


### Features

* analysis module, and quality gates that fail in CI ([#38](https://github.com/vuhnger/kubeedge-testbed/issues/38)) ([51c9473](https://github.com/vuhnger/kubeedge-testbed/commit/51c9473bf6b321211188017d618410c97651803b))

## [0.3.1](https://github.com/vuhnger/kubeedge-testbed/compare/v0.3.0...v0.3.1) (2026-08-25)


### Bug Fixes

* **smoke:** ask mgen to log what it transmitted ([#36](https://github.com/vuhnger/kubeedge-testbed/issues/36)) ([805d6f2](https://github.com/vuhnger/kubeedge-testbed/commit/805d6f292eb76a5b63488e75984b772bb66cebb3))

## [0.3.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.2.0...v0.3.0) (2026-08-25)


### Features

* measurements land in postgres instead of files nobody can query ([#33](https://github.com/vuhnger/kubeedge-testbed/issues/33)) ([0377082](https://github.com/vuhnger/kubeedge-testbed/commit/03770829ed7483532233041aeeff596843ff9c6b))


### Bug Fixes

* a cycle could start while the node was still impaired ([#30](https://github.com/vuhnger/kubeedge-testbed/issues/30)) ([1fd13e4](https://github.com/vuhnger/kubeedge-testbed/commit/1fd13e47e314a2903eef6c2933deaf46a2829970))
* an impairment that failed reported success, and nothing said so ([#34](https://github.com/vuhnger/kubeedge-testbed/issues/34)) ([39e4a45](https://github.com/vuhnger/kubeedge-testbed/commit/39e4a45269938471a745da2b9cef8324b40f1aa6))
* the mesh tunnel had no way to find the other node ([#32](https://github.com/vuhnger/kubeedge-testbed/issues/32)) ([6e62822](https://github.com/vuhnger/kubeedge-testbed/commit/6e62822069854338def859b36e47da3696d20260))

## [0.2.0](https://github.com/vuhnger/kubeedge-testbed/compare/v0.1.0...v0.2.0) (2026-08-24)


### Features

* bake edgecore into the OpenWrt image ([78d4ffd](https://github.com/vuhnger/kubeedge-testbed/commit/78d4ffd371036b01ef88044b4694642a61394a00))
* build edgecore and keadm against musl with cgo ([3a52f05](https://github.com/vuhnger/kubeedge-testbed/commit/3a52f05f7f92e21f3519bb0548fd265f53631e4f))
* configure edgecore directly instead of using keadm join ([ef09875](https://github.com/vuhnger/kubeedge-testbed/commit/ef09875d4552abfce30204416962ae705436e145))
* experiments can actually be run, and their data survives a partition ([#20](https://github.com/vuhnger/kubeedge-testbed/issues/20)) ([556178e](https://github.com/vuhnger/kubeedge-testbed/commit/556178e4d626119352b3d7f6aa5f93443e499953))
* manage the GitHub repository with terraform ([ed228f8](https://github.com/vuhnger/kubeedge-testbed/commit/ed228f855187013c55bbb15f06e30278c380a930))
* testbed scaffold with topology-driven generation and GitOps pipeline ([#1](https://github.com/vuhnger/kubeedge-testbed/issues/1)) ([c87f6ab](https://github.com/vuhnger/kubeedge-testbed/commit/c87f6abeccbd071a190ab40c04fbd552c438b50c))


### Bug Fixes

* a failing smoke check no longer blocks its own fix from deploying ([#17](https://github.com/vuhnger/kubeedge-testbed/issues/17)) ([5b4f8e9](https://github.com/vuhnger/kubeedge-testbed/commit/5b4f8e95595ffe2abbf61cddf40709b7435236b6))
* a scheduled partition lifted itself within milliseconds ([#21](https://github.com/vuhnger/kubeedge-testbed/issues/21)) ([9dfdfa2](https://github.com/vuhnger/kubeedge-testbed/commit/9dfdfa2408cc249e3aa007f43dbe7ec04f50de5f))
* an unhealthy workload no longer blocks the revision that fixes it ([#23](https://github.com/vuhnger/kubeedge-testbed/issues/23)) ([9e4ea33](https://github.com/vuhnger/kubeedge-testbed/commit/9e4ea33f4c065582355f6a6c952d473932f4667b))
* apply waited for a command that could only finish once the partition ended ([#25](https://github.com/vuhnger/kubeedge-testbed/issues/25)) ([7eec417](https://github.com/vuhnger/kubeedge-testbed/commit/7eec41798da534d6c5b8e9e41ccd8dda6f9e6f59))
* drop the EdgeDNS upstream cache on OpenWrt nodes ([#11](https://github.com/vuhnger/kubeedge-testbed/issues/11)) ([5acc6cc](https://github.com/vuhnger/kubeedge-testbed/commit/5acc6cc3ba5bc8d491c59a21008b7a3517fdbfca))
* enable EdgeDNS on the mesh agent ([#9](https://github.com/vuhnger/kubeedge-testbed/issues/9)) ([fd6373a](https://github.com/vuhnger/kubeedge-testbed/commit/fd6373a1bfefd89accb1535201587daaeaee6cac))
* enable metaserver and dynamiccontroller, keep dnsmasq off the edgemesh address ([a29148b](https://github.com/vuhnger/kubeedge-testbed/commit/a29148ba4544419e9bf58ea229b5cae1740e4f81))
* enlarge the OpenWrt rootfs and configure every ethernet port ([45cc959](https://github.com/vuhnger/kubeedge-testbed/commit/45cc959582d7e97c0b6401eb36359036fd261493))
* give every edge workload a resolver that answers without the cloud ([#16](https://github.com/vuhnger/kubeedge-testbed/issues/16)) ([9184e9e](https://github.com/vuhnger/kubeedge-testbed/commit/9184e9e72111af52bb3a7e2dbe526a76ff838567))
* give the edge node a non loopback resolver ([#12](https://github.com/vuhnger/kubeedge-testbed/issues/12)) ([c72c54e](https://github.com/vuhnger/kubeedge-testbed/commit/c72c54e3986ee58c785cebc8665c3accc3c0691c))
* ldd exits non-zero on static binaries, which pipefail turned into a failure ([912ec2e](https://github.com/vuhnger/kubeedge-testbed/commit/912ec2e1511e1e021e291e2451b1018295ced988))
* make lab a full environment and unblock release-please ([0fa65e1](https://github.com/vuhnger/kubeedge-testbed/commit/0fa65e1e0e045c59c78b4db62621bc7ee8c57850))
* make the edge configuration actually take effect ([#5](https://github.com/vuhnger/kubeedge-testbed/issues/5)) ([1af6e2d](https://github.com/vuhnger/kubeedge-testbed/commit/1af6e2dd2e6ba9d1d0379132c2e2e3eb5803d072))
* mgen ends a run with the stop command, not a STOP event ([#19](https://github.com/vuhnger/kubeedge-testbed/issues/19)) ([914e185](https://github.com/vuhnger/kubeedge-testbed/commit/914e1851457d41c9eb03b31275ddd6e93e9e6bc7))
* mgen takes commands without a leading dash, and edge logs need the stream tunnel ([#4](https://github.com/vuhnger/kubeedge-testbed/issues/4)) ([8bea90c](https://github.com/vuhnger/kubeedge-testbed/commit/8bea90c79b8e43e648d9903a69c4ce893d64631f))
* point the mesh agent at MetaServer so EdgeDNS can list services ([#10](https://github.com/vuhnger/kubeedge-testbed/issues/10)) ([4c058d8](https://github.com/vuhnger/kubeedge-testbed/commit/4c058d8c7b85eccaa73aeb862473e886b735b6c7))
* staging mirrors exp, and the mgen image actually builds ([#3](https://github.com/vuhnger/kubeedge-testbed/issues/3)) ([7a76592](https://github.com/vuhnger/kubeedge-testbed/commit/7a7659298bb791d55ca43893077147cf86142036))
* the bootstrap guard never skipped ([#13](https://github.com/vuhnger/kubeedge-testbed/issues/13)) ([f243c5a](https://github.com/vuhnger/kubeedge-testbed/commit/f243c5a7971946a94e2518ca30834f55440ba9d3))
* the metrics collector could not write the spool it exists to write ([#18](https://github.com/vuhnger/kubeedge-testbed/issues/18)) ([5399b46](https://github.com/vuhnger/kubeedge-testbed/commit/5399b4628398d577da7cbeb29485ccc3234fd4a1))
* the probe hung through the partition and then reported success ([#28](https://github.com/vuhnger/kubeedge-testbed/issues/28)) ([38e69ea](https://github.com/vuhnger/kubeedge-testbed/commit/38e69eab0d0efd6f952676251ce48aced8560c6a))
* the promotion gate tested a moving tag ([#27](https://github.com/vuhnger/kubeedge-testbed/issues/27)) ([acc0135](https://github.com/vuhnger/kubeedge-testbed/commit/acc0135a8bae9202bf291ddd398910aa7eea22d9))
* the reachability probe answered from an already open connection ([#24](https://github.com/vuhnger/kubeedge-testbed/issues/24)) ([4ca4e5b](https://github.com/vuhnger/kubeedge-testbed/commit/4ca4e5bccea2d1a67dabaaedfc9d184711926431))
* the receiver exited a quarter second after starting ([#29](https://github.com/vuhnger/kubeedge-testbed/issues/29)) ([a7ea424](https://github.com/vuhnger/kubeedge-testbed/commit/a7ea42406870400fcce09c7dfb6a3e82a75f4224))
* the spool lived on tmpfs and dnsmasq kept stealing the EdgeMesh address ([#22](https://github.com/vuhnger/kubeedge-testbed/issues/22)) ([406215a](https://github.com/vuhnger/kubeedge-testbed/commit/406215a7aeac794c923cc047bc3da99aa0acb1eb))
* the traffic scripts named a placeholder mgen cannot resolve ([#26](https://github.com/vuhnger/kubeedge-testbed/issues/26)) ([256c7d0](https://github.com/vuhnger/kubeedge-testbed/commit/256c7d01dfcb6be0742d06f5d99111c9d8fd5b6c))
