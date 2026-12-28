// SPDX-License-Identifier: Apache-2.0

// Read the actual exported memory after a guest trap or proc_exit.
// Never call the guest again, since a new call may reuse the frame.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <wasmedge/wasmedge.h>

#define OK(expr) assert((expr).Code == 0)
#define NAME(s) WasmEdge_StringWrap(s, sizeof(s) - 1)

static void check(const char *path, enum WasmEdge_RunMode mode, int status,
                  uint32_t address, unsigned expected) {
    WasmEdge_ConfigureContext *config = WasmEdge_ConfigureCreate();
    WasmEdge_ConfigureSetRunMode(config, mode);
    WasmEdge_ConfigureAddHostRegistration(config, WasmEdge_HostRegistration_Wasi);
    WasmEdge_VMContext *vm = WasmEdge_VMCreate(config, NULL);
    WasmEdge_ConfigureDelete(config);
    OK(WasmEdge_VMLoadWasmFromFile(vm, path));
    OK(WasmEdge_VMValidate(vm));
    OK(WasmEdge_VMInstantiate(vm));
    WasmEdge_Result result = WasmEdge_VMExecute(vm, NAME("_start"), NULL, 0, NULL, 0);
    if (status < 0) {
        assert(WasmEdge_ResultGetCode(result) == WasmEdge_ErrCode_Unreachable);
    } else {
        WasmEdge_ModuleInstanceContext *wasi =
            WasmEdge_VMGetImportModuleContext(vm, WasmEdge_HostRegistration_Wasi);
        assert(WasmEdge_ResultOK(result));
        assert(WasmEdge_ModuleInstanceWASIGetExitCode(wasi) == (uint32_t)status);
    }
    const WasmEdge_ModuleInstanceContext *module = WasmEdge_VMGetActiveModule(vm);
    WasmEdge_MemoryInstanceContext *memory = WasmEdge_ModuleInstanceFindMemory(module, NAME("memory"));
    assert(memory);
    uint8_t actual;
    OK(WasmEdge_MemoryInstanceGetData(memory, &actual, address, 1));
    if (actual != expected) {
        fprintf(stderr, "%s mode %d memory[%u] = %u, expected %u\n",
                path, mode, address, actual, expected);
        exit(1);
    }
    WasmEdge_VMDelete(vm);
}

int main(int argc, char **argv) {
    assert(argc == 6);
    WasmEdge_LogOff();
    int status = atoi(argv[3]);
    uint32_t address = strtoul(argv[4], NULL, 10);
    unsigned expected = strtoul(argv[5], NULL, 10);
    check(argv[1], WasmEdge_RunMode_Interpreter, status, address, expected);
    check(argv[1], WasmEdge_RunMode_JIT, status, address, expected);
    check(argv[2], WasmEdge_RunMode_AOT, status, address, expected);
    printf("WasmEdge retained byte %u at %u in all three modes.\n", expected, address);
}
