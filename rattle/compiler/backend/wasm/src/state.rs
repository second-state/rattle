// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! What the whole module shares: the program's items, the instances that are needed so far, the
//! function table and the data.

use crate::emit::{Signature, Val};
use base::ItemId;
use layout::{Concrete, Environment, ItemMap, Types, View};
use limits::CompilationConfig;
use mir::{Declaration, Format, Generics, IntTy, List, PackedDeclaration, PackedFunction, Term, Ty};
use std::collections::HashMap;

/// Why a function or the program can't be compiled.
pub type Stop = String;

pub type R<T> = Result<T, Stop>;

/// The lowest address that holds anything. A null pointer and small offsets from one trap nowhere,
/// but no value lives there.
pub const STACK_LIMIT: u64 = 1024;

/// What `main` returns after a panic, as a shell reports a process that `SIGILL` killed.
pub const PANICKED: i32 = 132;

/// The same for a stack, heap, type or table overflow, as for `SIGTRAP`.
pub const OVERFLOWED: i32 = 133;

/// A scalar that fits one WebAssembly value.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Scalar {
    Bool,
    Int(IntTy),
    Pointer,
    F32,
    F64,
}

impl Scalar {
    pub fn val(self) -> Val {
        match self {
            Scalar::Bool => Val::I32,
            Scalar::Int(ty) => {
                if ty.width() <= 32 {
                    Val::I32
                } else {
                    Val::I64
                }
            }
            Scalar::Pointer => Val::I64,
            Scalar::F32 => Val::F32,
            Scalar::F64 => Val::F64,
        }
    }

    pub fn size(self) -> u64 {
        match self {
            Scalar::Bool => 1,
            Scalar::Int(ty) => (ty.width() / 8) as u64,
            Scalar::Pointer => 8,
            Scalar::F32 => 4,
            Scalar::F64 => 8,
        }
    }

    pub fn is_signed(self) -> bool {
        match self {
            Scalar::Int(ty) => ty.is_signed(),
            _ => false,
        }
    }

    pub fn is_float(self) -> bool {
        matches!(self, Scalar::F32 | Scalar::F64)
    }

    /// The width in bits of an integer, a `bool` or a pointer.
    pub fn bits(self) -> u32 {
        (self.size() * 8) as u32
    }
}

/// How a value of a type is held.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// It has no size, so nothing holds it.
    Zero,
    /// One WebAssembly value.
    Word(Scalar),
    /// Bytes in memory. A WebAssembly value of it is their address, as an `i32`.
    Memory,
}

#[derive(Clone, Copy, Debug)]
pub struct Info {
    pub kind: Kind,
    pub size: u64,
    pub align: u64,
}

/// The scalar of a type that is no struct, enum or array, unless it is a 128-bit integer.
pub fn scalar_of(ty: Ty) -> Option<Scalar> {
    match ty {
        Ty::Bool => Some(Scalar::Bool),
        Ty::Usize => Some(Scalar::Int(IntTy::U64)),
        Ty::Isize => Some(Scalar::Int(IntTy::I64)),
        Ty::RawPointer | Ty::NonNull => Some(Scalar::Pointer),
        Ty::Int(IntTy::U128) | Ty::Int(IntTy::I128) => None,
        Ty::Int(int) => Some(Scalar::Int(int)),
        Ty::Float(Format::Binary32) | Ty::MaybeNan(Format::Binary32) => Some(Scalar::F32),
        Ty::Float(Format::Binary64) | Ty::MaybeNan(Format::Binary64) => Some(Scalar::F64),
        Ty::Unit | Ty::Term(_) => None,
    }
}

/// A function with all its generic arguments.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Callee {
    pub id: ItemId,
    pub arguments: Vec<Concrete>,
}

/// Where an enum's tag is, and what it holds for each variant.
pub struct TagInfo {
    pub offset: u64,
    pub size: u64,
    pub untagged: Option<u32>,
    pub tags: Vec<Option<u64>>,
}

/// The imports from WASI, in the order of their indices.
pub const IMPORTS: [(&str, &[Val], bool); 46] = [
    ("proc_exit", &[Val::I32], false),
    ("fd_write", &[Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("fd_read", &[Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("fd_close", &[Val::I32], true),
    ("fd_seek", &[Val::I32, Val::I64, Val::I32, Val::I32], true),
    ("fd_fdstat_get", &[Val::I32, Val::I32], true),
    ("fd_prestat_get", &[Val::I32, Val::I32], true),
    ("fd_prestat_dir_name", &[Val::I32, Val::I32, Val::I32], true),
    (
        "path_open",
        &[
            Val::I32,
            Val::I32,
            Val::I32,
            Val::I32,
            Val::I32,
            Val::I64,
            Val::I64,
            Val::I32,
            Val::I32,
        ],
        true,
    ),
    ("args_sizes_get", &[Val::I32, Val::I32], true),
    ("args_get", &[Val::I32, Val::I32], true),
    ("environ_sizes_get", &[Val::I32, Val::I32], true),
    ("environ_get", &[Val::I32, Val::I32], true),
    ("clock_time_get", &[Val::I32, Val::I64, Val::I32], true),
    ("random_get", &[Val::I32, Val::I32], true),
    ("fd_filestat_get", &[Val::I32, Val::I32], true),
    (
        "path_filestat_get",
        &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32],
        true,
    ),
    ("path_unlink_file", &[Val::I32, Val::I32, Val::I32], true),
    ("path_readlink", &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("path_symlink", &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32], true),
    (
        "path_link",
        &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32, Val::I32, Val::I32],
        true,
    ),
    ("path_create_directory", &[Val::I32, Val::I32, Val::I32], true),
    ("path_remove_directory", &[Val::I32, Val::I32, Val::I32], true),
    (
        "path_rename",
        &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32, Val::I32],
        true,
    ),
    ("fd_readdir", &[Val::I32, Val::I32, Val::I32, Val::I64, Val::I32], true),
    ("fd_sync", &[Val::I32], true),
    ("fd_datasync", &[Val::I32], true),
    ("fd_filestat_set_size", &[Val::I32, Val::I64], true),
    ("fd_pread", &[Val::I32, Val::I32, Val::I32, Val::I64, Val::I32], true),
    ("fd_pwrite", &[Val::I32, Val::I32, Val::I32, Val::I64, Val::I32], true),
    ("sched_yield", &[], true),
    ("poll_oneoff", &[Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("fd_tell", &[Val::I32, Val::I32], true),
    ("fd_fdstat_set_flags", &[Val::I32, Val::I32], true),
    // WasmEdge's sockets, which are no part of WASI preview 1. A module imports only what it uses.
    ("sock_open", &[Val::I32, Val::I32, Val::I32], true),
    ("sock_bind", &[Val::I32, Val::I32, Val::I32], true),
    ("sock_listen", &[Val::I32, Val::I32], true),
    ("sock_accept", &[Val::I32, Val::I32], true),
    ("sock_connect", &[Val::I32, Val::I32, Val::I32], true),
    (
        "sock_recv",
        &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32, Val::I32],
        true,
    ),
    ("sock_send", &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("sock_shutdown", &[Val::I32, Val::I32], true),
    ("sock_getpeeraddr", &[Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("sock_getlocaladdr", &[Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("sock_setsockopt", &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32], true),
    ("sock_getsockopt", &[Val::I32, Val::I32, Val::I32, Val::I32, Val::I32], true),
];

pub const PROC_EXIT: u32 = 0;

/// The crate that holds what the target needs of the library: Linux's system calls over WASI, the
/// pages, and arithmetic on 128 bits.
pub const SUPPORT_CRATE: &str = "wasi";

/// The modules of that crate whose functions the backend calls.
const SUPPORT_MODULES: [&str; 8] = ["calls", "files", "sockets", "pages", "bits", "wide", "sha256", "fused"];

pub struct NamedFunction {
    name: String,
    function: PackedFunction,
}

impl NamedFunction {
    pub fn name(&self) -> &String {
        &self.name
    }

    pub fn item(&self) -> &PackedFunction {
        &self.function
    }
}

/// A whole program's MIR: every crate's functions and declarations.
pub struct Program {
    functions: HashMap<ItemId, NamedFunction>,
    items: ItemMap,
    statics: HashMap<ItemId, PackedDeclaration>,
}

impl Program {
    pub fn new(limits: CompilationConfig) -> Self {
        Program {
            functions: HashMap::new(),
            items: ItemMap::new(limits),
            statics: HashMap::new(),
        }
    }

    pub fn add_function(&mut self, id: ItemId, name: &str, function: PackedFunction) {
        let name = String::from(name);
        self.functions.insert(id, NamedFunction { name, function });
    }

    pub fn add_declaration(&mut self, id: ItemId, declaration: PackedDeclaration) {
        let own = match &declaration.get() {
            Declaration::Static(item) => Some(item.id),
            _ => None,
        };
        match own {
            Some(own) => {
                self.statics.insert(own, declaration);
            }
            None => self.items.insert(id, &declaration.get()),
        }
    }
}

pub struct Compiler<'u> {
    program: &'u Program,
    pub types: Types<'u>,
    pub stack_bytes: u64,
    /// The room for the thread locals, which the first pass measures, and how much is taken.
    pub tls_capacity: u64,
    pub tls_used: u64,

    signatures: Vec<Signature>,
    signature_ids: HashMap<Signature, u32>,

    /// The index of each instance among the module's own functions.
    instances: HashMap<Callee, u32>,
    pub queue: Vec<(u32, Callee)>,
    /// Each own function's type and, once it is compiled, its body.
    pub function_types: Vec<u32>,
    pub bodies: Vec<Vec<u8>>,
    pub names: Vec<String>,

    /// The functions that a pointer can name. A pointer is an index here, and the first is unused.
    pub table: Vec<u32>,
    table_slots: HashMap<u32, u32>,

    /// The bytes from `data_base` on.
    pub data: Vec<u8>,
    static_addresses: HashMap<ItemId, u64>,
    pub pending_statics: Vec<ItemId>,
    witness_tables: HashMap<Concrete, u64>,
    pub pending_tables: Vec<(Concrete, u64)>,
    /// The tables of witnesses, in the order in which the program came to need them.
    witness_order: Vec<(Concrete, u64)>,
    /// The traits whose witnesses the function being compiled opens, and how many it knew of each.
    pub opened: Vec<(ItemId, usize)>,
    type_tables: HashMap<Concrete, u64>,
    thread_locals: HashMap<ItemId, u64>,

    /// What couldn't be compiled, and aborts if it is reached.
    pub notes: Vec<String>,
    /// The system calls that the program makes and the support crate has no answer for.
    pub absent: Vec<String>,

    /// The index of each import that the module has, and which of them the code has called.
    import_slots: Vec<Option<u32>>,
    import_count: u32,
    pub used_imports: Vec<bool>,
}

impl<'u> Compiler<'u> {
    /// `enabled` says which imports the module has. The exit is always one, and is the first.
    pub fn new(program: &'u Program, stack_bytes: u64, enabled: &[bool], tls_capacity: u64) -> Self {
        let (mut import_slots, mut import_count) = (Vec::new(), 0);
        for index in 0..IMPORTS.len() {
            if index == 0 || enabled.get(index).copied().unwrap_or(true) {
                import_slots.push(Some(import_count));
                import_count += 1;
            } else {
                import_slots.push(None);
            }
        }
        let mut table = Vec::new();
        table.push(0);
        Compiler {
            program,
            types: Types::new(&program.items),
            stack_bytes,
            tls_capacity,
            tls_used: 0,
            signatures: Vec::new(),
            signature_ids: HashMap::new(),
            instances: HashMap::new(),
            queue: Vec::new(),
            function_types: Vec::new(),
            bodies: Vec::new(),
            names: Vec::new(),
            table,
            table_slots: HashMap::new(),
            data: Vec::new(),
            static_addresses: HashMap::new(),
            pending_statics: Vec::new(),
            witness_tables: HashMap::new(),
            pending_tables: Vec::new(),
            witness_order: Vec::new(),
            opened: Vec::new(),
            type_tables: HashMap::new(),
            thread_locals: HashMap::new(),
            notes: Vec::new(),
            absent: Vec::new(),
            import_slots,
            import_count,
            used_imports: vec![false; IMPORTS.len()],
        }
    }

    /// Where the stack starts, which grows down. The thread locals are above it, and then the data.
    pub fn stack_top(&self) -> u64 {
        STACK_LIMIT + self.stack_bytes
    }

    pub fn data_base(&self) -> u64 {
        STACK_LIMIT + self.stack_bytes + self.tls_capacity
    }

    pub fn function(&self, id: ItemId) -> Option<&'u NamedFunction> {
        self.program.functions.get(&id)
    }

    /// One of the support crate's functions, by its name alone.
    pub fn support_id(&self, name: &str) -> Option<ItemId> {
        let root = ItemId::root(SUPPORT_CRATE);
        if self.function(root.child(name)).is_some() {
            return Some(root.child(name));
        }
        for module in SUPPORT_MODULES.iter() {
            let id = root.child(module).child(name);
            if self.function(id).is_some() {
                return Some(id);
            }
        }
        None
    }

    pub fn find_static(&self, id: ItemId) -> Option<&'u PackedDeclaration> {
        self.program.statics.get(&id)
    }

    pub fn signature(&mut self, signature: Signature) -> u32 {
        if let Some(found) = self.signature_ids.get(&signature) {
            return *found;
        }
        let index = self.signatures.len() as u32;
        self.signatures.push(signature.clone());
        self.signature_ids.insert(signature, index);
        index
    }

    pub fn signatures(&self) -> &[Signature] {
        &self.signatures
    }

    // ---- Types

    pub fn info(&mut self, ty: Concrete) -> R<Info> {
        let layout = match self.types.layout(ty) {
            Ok(layout) => layout,
            Err(error) => return Err(format!("a type has no layout ({error:?})")),
        };
        let kind = match self.types.view(ty) {
            View::Scalar(scalar) => match scalar_of(scalar) {
                Some(word) => Kind::Word(word),
                None if layout.size() == 0 => Kind::Zero,
                None => Kind::Memory,
            },
            View::Const(_) | View::Witness(_) => return Err(String::from("a term is no type")),
            _ if layout.size() == 0 => Kind::Zero,
            _ => Kind::Memory,
        };
        Ok(Info {
            kind,
            size: layout.size(),
            align: layout.align(),
        })
    }

    /// The MIR scalar that a type is, such as a 128-bit integer.
    pub fn as_scalar(&self, ty: Concrete) -> Option<Ty> {
        match self.types.view(ty) {
            View::Scalar(scalar) => Some(scalar),
            _ => None,
        }
    }

    pub fn is_wide_int(&self, ty: Concrete) -> Option<bool> {
        match self.types.view(ty) {
            View::Scalar(Ty::Int(IntTy::U128)) => Some(false),
            View::Scalar(Ty::Int(IntTy::I128)) => Some(true),
            _ => None,
        }
    }

    /// A field's offset and type. The type has to be laid out already.
    pub fn field(&mut self, ty: Concrete, variant: u32, index: u64) -> R<(u64, Concrete)> {
        self.info(ty)?;
        if let View::Array(element, _) | View::Simd(element, _) = self.types.view(ty) {
            let size = self.info(element)?.size;
            return Ok((index * size, element));
        }
        let Some(shape) = self.types.try_shape(ty) else {
            if let View::MaybeUninit(inner) = self.types.view(ty) {
                return Ok((0, inner));
            }
            return Err(String::from("a type has no fields"));
        };
        match shape.field(variant, index) {
            Some(found) => Ok(found),
            None => Err(String::from("a type lacks a field")),
        }
    }

    pub fn tag_info(&mut self, ty: Concrete) -> R<TagInfo> {
        self.info(ty)?;
        let Some(shape) = self.types.try_shape(ty) else {
            return Err(String::from("a type has no variants"));
        };
        let mut tags = Vec::new();
        for variant in 0..shape.variant_count() {
            tags.push(shape.tag_of_variant(variant));
        }
        Ok(TagInfo {
            offset: shape.tag().offset(),
            size: shape.tag().size(),
            untagged: shape.untagged(),
            tags,
        })
    }

    pub fn field_count(&mut self, ty: Concrete, variant: u32) -> R<u64> {
        self.info(ty)?;
        match self.types.try_shape(ty).and_then(|shape| shape.field_count(variant)) {
            Some(count) => Ok(count),
            None => Err(String::from("a type lacks a variant")),
        }
    }

    pub fn instantiate(&mut self, generics: &Generics<'_>, arguments: &[Concrete]) -> R<Environment> {
        match self.types.instantiate(generics, arguments) {
            Ok(environment) if environment.all_have_values() => Ok(environment),
            Ok(_) => Err(String::from("a generic term has no value")),
            Err(error) => Err(format!("the generic arguments don't fit ({error:?})")),
        }
    }

    /// The environment of an item that has terms and no parameters, such as a static.
    pub fn item_environment<'t>(&mut self, terms: List<'t, Term<'t>>) -> R<Environment> {
        self.instantiate(
            &Generics {
                parameter_count: 0,
                terms,
            },
            &[],
        )
    }

    // ---- Functions

    /// The index of an instance among the module's own functions. It is compiled later.
    pub fn instance(&mut self, callee: Callee, signature: Signature) -> u32 {
        if let Some(found) = self.instances.get(&callee) {
            return *found;
        }
        let index = self.function_types.len() as u32;
        let ty = self.signature(signature);
        self.function_types.push(ty);
        self.bodies.push(Vec::new());
        let name = match self.function(callee.id) {
            Some(found) => String::from(found.name().as_str()),
            None => String::from("?"),
        };
        self.names.push(name);
        self.instances.insert(callee.clone(), index);
        self.queue.push((index, callee));
        index
    }

    /// Adds a function that the backend writes itself.
    pub fn add_function(&mut self, name: &str, signature: Signature, body: Vec<u8>) -> u32 {
        let index = self.function_types.len() as u32;
        let ty = self.signature(signature);
        self.function_types.push(ty);
        self.bodies.push(body);
        self.names.push(String::from(name));
        index
    }

    /// The index in WebAssembly's numbering, where the imports come first.
    pub fn wasm_index(&self, own: u32) -> u32 {
        own + self.import_count
    }

    /// The index of an import, which this marks as used.
    pub fn import(&mut self, index: usize) -> R<u32> {
        self.used_imports[index] = true;
        match self.import_slots[index] {
            Some(slot) => Ok(slot),
            None => Err(String::from("an import is missing")),
        }
    }

    pub fn has_import(&self, index: usize) -> bool {
        self.import_slots[index].is_some()
    }

    /// The pointer to one of the module's own functions.
    pub fn function_pointer(&mut self, own: u32) -> u64 {
        if let Some(found) = self.table_slots.get(&own) {
            return *found as u64;
        }
        let slot = self.table.len() as u32;
        self.table.push(own);
        self.table_slots.insert(own, slot);
        slot as u64
    }

    // ---- Data

    /// Reserves zeroed bytes, and gives their address.
    pub fn reserve(&mut self, size: u64, align: u64) -> u64 {
        let align = if align == 0 { 1 } else { align };
        let base = self.data_base();
        let mut address = base + self.data.len() as u64;
        while address % align != 0 {
            self.data.push(0);
            address += 1;
        }
        for _ in 0..size {
            self.data.push(0);
        }
        // No two values share an address, so that pointers to two statics of no size differ.
        if size == 0 {
            self.data.push(0);
        }
        address
    }

    pub fn write_data(&mut self, address: u64, bytes: &[u8]) {
        let start = (address - self.data_base()) as usize;
        for (index, byte) in bytes.iter().enumerate() {
            self.data[start + index] = *byte;
        }
    }

    pub fn read_data(&self, address: u64, size: u64) -> Vec<u8> {
        let start = (address - self.data_base()) as usize;
        self.data[start..start + size as usize].to_vec()
    }

    pub fn write_word(&mut self, address: u64, word: u64) {
        self.write_data(address, &word.to_le_bytes());
    }

    pub fn static_address(&mut self, id: ItemId) -> R<u64> {
        if let Some(found) = self.static_addresses.get(&id) {
            return Ok(*found);
        }
        let address = match self.find_static(id) {
            Some(declaration) => {
                let Declaration::Static(item) = declaration.get() else {
                    return Err(String::from("a static is damaged"));
                };
                let environment = self.item_environment(item.terms.clone())?;
                let Ok(ty) = environment.resolve(item.ty) else {
                    return Err(String::from("a static's type has no value"));
                };
                let info = self.info(ty)?;
                self.pending_statics.push(id);
                self.reserve(info.size, info.align.max(8))
            }
            // The runtime fills this one in before `main`.
            None if id == ItemId::input_bounds() => self.reserve(48, 8),
            None => return Err(String::from("a static is missing")),
        };
        self.static_addresses.insert(id, address);
        Ok(address)
    }

    /// The address of a thread local, among the running thread's.
    pub fn thread_local_address(&mut self, id: ItemId) -> R<u64> {
        if let Some(found) = self.thread_locals.get(&id) {
            return Ok(*found);
        }
        let Some(Declaration::ThreadLocal(item)) = self.types.declaration(id) else {
            return Err(String::from("a thread local is missing"));
        };
        let environment = self.item_environment(item.terms.clone())?;
        let Ok(ty) = environment.resolve(item.ty) else {
            return Err(String::from("a thread local's type has no value"));
        };
        let info = self.info(ty)?;
        // They are together and start as zeros, so that a spawn can set them aside for the new
        // thread's. The first pass only measures them.
        let align = info.align.max(8);
        let offset = (self.stack_top() + self.tls_used).next_multiple_of(align) - self.stack_top();
        self.tls_used = offset + info.size;
        if self.tls_capacity != 0 && self.tls_used > self.tls_capacity {
            return Err(String::from("the thread locals take more room than was measured"));
        }
        let address = self.stack_top() + offset;
        self.thread_locals.insert(id, address);
        Ok(address)
    }

    /// The table of a type: its size and its alignment.
    pub fn type_table(&mut self, ty: Concrete) -> u64 {
        if let Some(found) = self.type_tables.get(&ty) {
            return *found;
        }
        let address = self.reserve(16, 8);
        if let Ok(info) = self.info(ty) {
            self.write_word(address, info.size);
            self.write_word(address + 8, info.align);
        }
        self.type_tables.insert(ty, address);
        address
    }

    /// The table of a witness. Row `i` has the pointer to method `i`, and then the table of part `i`.
    /// It is filled in later.
    pub fn witness_table(&mut self, witness: Concrete) -> R<u64> {
        if let Some(found) = self.witness_tables.get(&witness) {
            return Ok(*found);
        }
        let View::Witness(id) = self.types.view(witness) else {
            return Ok(self.type_table(witness));
        };
        let Some(Declaration::Impl(found)) = self.types.declaration(id) else {
            return Err(String::from("an impl is missing"));
        };
        let rows = found.methods.len().max(found.parts.len()).max(1) as u64;
        let address = self.reserve(rows * 16, 8);
        self.witness_tables.insert(witness, address);
        self.witness_order.push((witness, address));
        self.pending_tables.push((witness, address));
        Ok(address)
    }

    /// The table of a type or of a witness.
    /// The witnesses of a trait that the program has tables of, which are all that a `dyn` of the
    /// trait can hold, since a table is the only thing that a `dyn` is made from.
    pub fn witnesses_of(&self, trait_id: ItemId) -> Vec<(Concrete, u64)> {
        let mut found = Vec::new();
        for (witness, address) in self.witness_order.iter() {
            let View::Witness(id) = self.types.view(*witness) else {
                continue;
            };
            if let Some(Declaration::Impl(declared)) = self.types.declaration(id) {
                if declared.trait_id == trait_id {
                    found.push((*witness, *address));
                }
            }
        }
        found
    }

    pub fn table_of(&mut self, term: Concrete) -> R<u64> {
        match self.types.view(term) {
            View::Witness(_) => self.witness_table(term),
            View::Const(_) => Err(String::from("a number has no table")),
            _ => Ok(self.type_table(term)),
        }
    }
}
