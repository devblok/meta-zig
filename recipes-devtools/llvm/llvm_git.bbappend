# Zig 0.17 links llvm-native statically and refuses an LLVM that lacks any
# default backend (AVR, Hexagon, Lanai, MSP430, Sparc, SystemZ, VE,
# WebAssembly and XCore are not in OE-Core's native list). Build all of
# them, only for the native variant and only while ZIGVERSION selects a
# Zig that uses this LLVM; target/nativesdk llvm and the 0.16 fallback,
# which brings its own private LLVM 21, keep OE-Core's list.
python () {
    if d.getVar('CLASSOVERRIDE') != 'class-native':
        return
    if bb.utils.vercmp_string_op(d.getVar('ZIGVERSION') or '0', '0.17', '>='):
        d.setVar('LLVM_TARGETS_TO_BUILD', 'all')
}
