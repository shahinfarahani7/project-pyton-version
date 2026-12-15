import '../device_capability_profile.dart';

/// Representative Exynos 9611 shapes for policy tests.
///
/// RAM figures are band representatives for [RamTierClassifier], not
/// MemTotal values read from a phone. CPU parts are the public Cortex-A73
/// and Cortex-A53 IDs for this SoC. They are not a dump of one device.
abstract final class Exynos9611Profiles {
  static const model = 'SM-A515F';
  static const cpuPartIds = <int>[0xD09, 0xD03];
  static const cpuImplementerIds = <int>[0x41];

  /// Below the 4096 MB T0 ceiling.
  static const marketed4GbClassTotalRamMb = 3840;

  /// At least 4096 MB and below the 6144 MB T1 ceiling.
  static const marketed6GbClassTotalRamMb = 5632;

  /// At least 6144 MB and below the 8192 MB T2 ceiling.
  static const marketed8GbClassTotalRamMb = 7424;

  static DeviceCapabilityProfile marketed4Gb() => _profile(marketed4GbClassTotalRamMb);

  static DeviceCapabilityProfile marketed6Gb() => _profile(marketed6GbClassTotalRamMb);

  static DeviceCapabilityProfile marketed8Gb() => _profile(marketed8GbClassTotalRamMb);

  static DeviceCapabilityProfile _profile(int totalRamMb) {
    return DeviceCapabilityProfile(
      manufacturer: 'Samsung',
      model: model,
      abi: 'arm64-v8a',
      cpuArchitecture: '8',
      cpuAbi: 'arm64-v8a',
      totalRamMb: totalRamMb,
      cpuCoreCount: 8,
      cpuPartIds: cpuPartIds,
      cpuImplementerIds: cpuImplementerIds,
      performanceCoreCount: 4,
      efficiencyCoreCount: 4,
    );
  }
}

/// Flags parsed from a `/proc/cpuinfo` Features line.
///
/// Absence means the token was not in the text that was parsed. It does not
/// mean a phone was measured.
class A51RcaCpuFeatures {
  const A51RcaCpuFeatures({
    required this.tokens,
    required this.neon,
    required this.dotProd,
    required this.i8mm,
    required this.fp16Arithmetic,
    required this.partIds,
    required this.implementerIds,
  });

  final Set<String> tokens;
  final bool neon;
  final bool dotProd;
  final bool i8mm;
  final bool fp16Arithmetic;
  final List<int> partIds;
  final List<int> implementerIds;

  static A51RcaCpuFeatures parse(String cpuinfo) {
    final tokens = <String>{};
    final parts = <int>[];
    final implementers = <int>[];
    for (final rawLine in cpuinfo.split('\n')) {
      final separator = rawLine.indexOf(':');
      if (separator < 0) {
        continue;
      }
      final key = rawLine.substring(0, separator).trim().toLowerCase();
      final value = rawLine.substring(separator + 1).trim().toLowerCase();
      switch (key) {
        case 'features':
          tokens.addAll(value.split(RegExp(r'\s+')).where((token) => token.isNotEmpty));
        case 'cpu part':
          final part = int.tryParse(value);
          if (part != null) {
            parts.add(part);
          }
        case 'cpu implementer':
          final implementer = int.tryParse(value);
          if (implementer != null) {
            implementers.add(implementer);
          }
      }
    }
    return A51RcaCpuFeatures(
      tokens: tokens,
      neon: tokens.contains('asimd') || tokens.contains('neon'),
      dotProd: tokens.contains('asimddp'),
      i8mm: tokens.contains('i8mm'),
      fp16Arithmetic: tokens.contains('fphp') || tokens.contains('asimdhp'),
      partIds: parts,
      implementerIds: implementers,
    );
  }
}
