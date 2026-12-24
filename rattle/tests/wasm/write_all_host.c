// SPDX-License-Identifier: Apache-2.0

// Give both the certified loop and the ordinary std::io::write_all build
// the same replies. Check every request before modifying guest memory.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wasmedge/wasmedge.h>

#define OK(expr) assert((expr).Code == 0)
#define NAME(s) WasmEdge_StringWrap(s, strlen(s))

static const char text[] = "Hello, World!\n";
enum { SIZE = sizeof(text) - 1, INTERRUPTED = 27 };

// Negative numbers stand for Preview 1 errno. An error poisons the count.
struct script {
    const int *reply;
    unsigned left, offset, status;
};

static WasmEdge_Result write_bytes(void *data, const WasmEdge_CallingFrameContext *frame,
                                   const WasmEdge_Value *in, WasmEdge_Value *out) {
    struct script *s = data;
    assert(s->left && WasmEdge_ValueGetI32(in[0]) == 1 && WasmEdge_ValueGetI32(in[2]) == 1);
    uint32_t vector = WasmEdge_ValueGetI32(in[1]), slot = WasmEdge_ValueGetI32(in[3]);
    WasmEdge_MemoryInstanceContext *mem = WasmEdge_CallingFrameGetMemoryInstance(frame, 0);
    uint32_t io[2];
    OK(WasmEdge_MemoryInstanceGetData(mem, (uint8_t *)io, vector, 8));
    assert(s->offset < SIZE && io[1] == SIZE - s->offset);
    uint8_t bytes[SIZE];
    OK(WasmEdge_MemoryInstanceGetData(mem, bytes, io[0], io[1]));
    assert(!memcmp(bytes, text + s->offset, io[1]));

    int response = *s->reply++;
    s->left--;
    uint32_t n = response < 0 ? UINT32_MAX : (uint32_t)response;
    if (response > 0) s->offset += n;
    OK(WasmEdge_MemoryInstanceSetData(mem, (uint8_t *)&n, slot, 4));
    out[0] = WasmEdge_ValueGenI32(response < 0 ? -response : 0);
    return WasmEdge_Result_Success;
}

static WasmEdge_Result terminate(void *data, const WasmEdge_CallingFrameContext *frame,
                                const WasmEdge_Value *in, WasmEdge_Value *out) {
    struct script *s = data;
    assert(WasmEdge_ValueGetI32(in[0]) == 1 && !s->status);
    s->status = 1;
    return WasmEdge_Result_Terminate;
}

static WasmEdge_Result unexpected(void *data, const WasmEdge_CallingFrameContext *frame,
                                 const WasmEdge_Value *in, WasmEdge_Value *out) {
    abort();
}

static void bind_host(WasmEdge_ModuleInstanceContext *wasi, struct script *s, const char *name,
                      unsigned arity, WasmEdge_HostFunc_t function) {
    WasmEdge_ValType i = WasmEdge_ValTypeGenI32();
    WasmEdge_ValType inputs[] = {i, i, i, arity == 5 ? WasmEdge_ValTypeGenI64() : i, i};
    WasmEdge_FunctionTypeContext *type = WasmEdge_FunctionTypeCreate(inputs, arity, &i, arity != 1);
    OK(WasmEdge_ModuleInstanceAddFunction(wasi, NAME(name),
        WasmEdge_FunctionInstanceCreate(type, function, s, 0)));
    WasmEdge_FunctionTypeDelete(type);
}

static void run(WasmEdge_VMContext *vm, struct script *s, const int *replies,
                unsigned length, unsigned status) {
    *s = (struct script){.reply = replies, .left = length};
    OK(WasmEdge_VMInstantiate(vm));
    WasmEdge_Result result = WasmEdge_VMExecute(vm, NAME("_start"), NULL, 0, NULL, 0);
    assert(WasmEdge_ResultOK(result) && s->left == 0 && s->status == status);
    assert((s->offset == SIZE) == (status == 0));
}

static void exercise(const char *path, int certified) {
    struct script s;
    WasmEdge_VMContext *vm = WasmEdge_VMCreate(NULL, NULL);
    WasmEdge_ModuleInstanceContext *wasi = WasmEdge_ModuleInstanceCreate(NAME("wasi_snapshot_preview1"));
    bind_host(wasi, &s, "fd_write", 4, write_bytes);
    bind_host(wasi, &s, "proc_exit", 1, terminate);
    // The ordinary runtime shares transfer code with these operations.
    bind_host(wasi, &s, "fd_read", 4, unexpected);
    bind_host(wasi, &s, "fd_pread", 5, unexpected);
    bind_host(wasi, &s, "fd_pwrite", 5, unexpected);
    OK(WasmEdge_VMRegisterModuleFromImport(vm, wasi));
    OK(WasmEdge_VMLoadWasmFromFile(vm, path));
    OK(WasmEdge_VMValidate(vm));

    run(vm, &s, (int[]){SIZE}, 1, 0);
    run(vm, &s, (int[]){0}, 1, 1);
    for (int n = 1; n < SIZE; ++n) {
        run(vm, &s, (int[]){n, -INTERRUPTED, -INTERRUPTED, SIZE - n}, 4, 0);
        run(vm, &s, (int[]){n, 0}, 2, 1);
    }
    int slow[SIZE * 2];
    for (int i = 0; i < SIZE; ++i) {
        slow[2 * i] = -INTERRUPTED;
        slow[2 * i + 1] = 1;
    }
    run(vm, &s, slow, SIZE * 2, 0);
    for (int e = 1; e <= 76; ++e) {
        if (e != INTERRUPTED) run(vm, &s, (int[]){3, -e}, 2, 1);
    }
    // Outside the host contract. Never expose a bad count to the standard library.
    if (certified) run(vm, &s, (int[]){3, SIZE}, 2, 1);
    WasmEdge_VMDelete(vm);
    WasmEdge_ModuleInstanceDelete(wasi);
}

int main(int argc, char **argv) {
    assert(argc == 3);
    exercise(argv[1], 1);
    exercise(argv[2], 0);
    puts("write_all passed 104 reply sequences on both builds and rejected an excessive count.");
}
