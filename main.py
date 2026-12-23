#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
======================================================================
 Blend -> Code  (all-in-one file)
======================================================================
 Just run:  python main.py
 -> starts the web server and opens the browser automatically.
 -> Upload a .blend file there, copy the code, paste it into an AI
    chat or run it directly in Blender. The output is code only.

 Alternatives:
    python main.py 8010             different port
    python main.py --no-browser     do not open the browser
    python main.py scene.blend      CLI: print code to stdout
    python main.py scene.blend -o out.py
    python main.py --help           all options

 Requirements: Python 3.10+ (standard library only).
 Compressed .blend files are read with a built-in decoder, or faster
 with the optional package 'zstandard' (--install-zstandard).

 This file contains: the tinyblend SDNA parser (MIT license, see the
 comment before the parser code), the exporter and the web UI.
======================================================================
"""


# ======================================================================

# SDNA parser: tinyblend (MIT license, Copyright Gabriel Dube)

# ======================================================================

# -*- coding: utf-8 -*-
"""
Assets loader for the blender file format (.blend).

Usage:

```python
from tinyblend import BlendFile

blend_file = BlendFile('myblend.blend')
scenes = blend_file.list('Scene')

for scene in scenes:
    print(scene.id.name)

# Dont know the fields names of a certain blender struct, no problem:
print(blend_file.tree('World'))

```

Author: Gabriel Dube
"""

"""
MIT License

Copyright (c) 2016 Gabriel Dubé

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from struct import Struct
from enum import Enum
from collections import namedtuple
from weakref import ref
import io
import keyword
import re

# List of base types found in blend fields and their struct char representation.
_BASE_TYPES = {'float':'f', 'double':'d', 'int':'i', 'short':'h', 'char':'c', 'uint64_t':'Q', 'uchar':'B', 'ushort':'H', 'uint':'I', 'int64_t':'q', 'int8_t':'b', 'uint8_t':'B', 'int16_t':'h', 'uint16_t':'H', 'int32_t':'i', 'uint32_t':'I', 'bool':'B'}

class BlenderFileException(Exception):
    """
        Base exception class for blender import related exceptions

        author: Gabriel Dube
    """
    def __init__(self, message):
        self.message = message

    def __repr__(self):
        return "Error while executing action on blender file: {}".format(repr(self.message))

class BlenderFileImportException(BlenderFileException):
    """
        Exception raised when a blender file import fails.
        
        author: Gabriel Dube
    """
    def __init__(self, message):
        super().__init__(message)

class BlenderFileReadException(BlenderFileException):
    """
        Exception raised when reading bad values from a blend file
        author: Gabriel Dube
    """
    def __init__(self, message):
        super().__init__(message)

class NamedStruct(object):
    """
        A type that fuse namedtuple and Struct together.
    """

    __fields__ = ('names', 'format')
    def __init__(self, name, fmt, *fields):
        self.format = Struct(fmt)
        self.names = namedtuple(name, fields)

    @classmethod
    def from_namedtuple(cls, ntuple, fmt):
        """
            Build a NamedStruct from a namedtuple

            Author: Gabriel Dube
        """
        named_struct = super(NamedStruct, cls).__new__(cls)
        named_struct.format = Struct(fmt)
        named_struct.names = ntuple

        return named_struct

    def unpack(self, data):
        x, y = len(data), self.format.size
        if y == 0:
            return ()
        if (x > y) and (x % y == 0):
            return tuple(self.iter_unpack(data))

        return self.names(*self.format.unpack(data))

    def unpack_from(self, data, offset):
        return self.names(*self.format.unpack_from(data, offset))

    def iter_unpack(self, data):
        return (self.names(*d) for d in self.format.iter_unpack(data))

class AddressLookup(object):
    """
        Descriptor that wraps get/set actions on pointer fields.
    """
    __slots__ = ['name', 'value']

    def __init__(self, name):
        # ptr is the suffix given to all pointer fields in compile_fmt
        self.name = 'ptr_'+name
        self.value = None

    def __set__(self, instance, value):
        raise AttributeError('Attribute cannot be setted')

    def __get__(self, instance, cls):
        if instance is None:
            return self
        cache = instance.__dict__.setdefault('_ptr_cache', {})
        if self.name in cache:
            return cache[self.name]
        ptr = getattr(instance, self.name)
        value = None
        if type(ptr) is int and ptr != 0:
            try:
                value = instance.file._from_address(ptr)
            except Exception:
                value = None
        elif type(ptr) is tuple:
            value = instance.file._from_addresses(ptr)
        cache[self.name] = value
        return value

    def __delete__(self, instance):
        raise AttributeError('Attribute cannot be deleted')

class BlenderObject(object):
    """
        Blender object base. Unpack raw data depending on the subclass format string.

        Class names:
            VERSION: Version of the blend file for this struct. (Blender structures change with blender versions)

        Instance names:
            file: The parent file of this object

        Pointer Fields:
            In order to read pointer fields, a lookup in the blend file is neccesary.
            This class keeps a weakref to to its parent blend file. If the parent file
            is closed or freed, the pointer lookup will raise a RuntimeError

        author: Gabriel Dube
    """
    # Cache for BlenderObject subclasses. Dict of {VERSION: {CLASS_NAME: CLASS}}
    CACHE = {}
    
    # Version of the blend file. Overriden in subclasses.
    VERSION = None

    # Format Struct to unpack the raw data. Overriden in subclasses
    FMT = None

    # List of (subclasses, offset) in the object. Overriden is subclasses 
    CLASSES = None

    @staticmethod
    def _set_fields(names, data, obj):
        """
            Unpack the base types (float, int, etc) from the raw data to the object

            author: Gabriel Dube
        """
        template = re.compile(r'(.+)_\d+_(\d+)')
        gen = zip(names, data)
        while True:
            name, value = gen.__next__()
            match = template.findall(name)
            if len(match) == 0:
                setattr(obj, name, value)
            else:
                field_name, array_len = match[0]
                arr = [value]
                for i in range(int(array_len)-1):
                    _, value = gen.__next__()
                    arr.append(value)
                setattr(obj, field_name, tuple(arr))


    def __new__(cls, file, data):
        # Array of nested structs: data holds count*struct_size bytes -> tuple of instances
        try:
            _fs = cls.FMT.format.size if cls.FMT is not None else 0
        except Exception:
            _fs = 0
        if _fs and len(data) > _fs and len(data) % _fs == 0:
            return tuple(cls(file, data[i:i+_fs]) for i in range(0, len(data), _fs))
        obj = super(BlenderObject, cls).__new__(cls)
        obj._file = file

        # Unpack structures from the raw data to the object
        for cls_, slice, name in cls.CLASSES:
            obj_ = cls_(file, data[slice])
            setattr(obj, name, obj_)

        try:
            BlenderObject._set_fields(cls.FMT.names._fields, cls.FMT.unpack(data), obj)
        except StopIteration:
            pass

        return obj

    def __eq__(self, other):
        if type(other) is not type(self):
            return False

        eq = False
        template = re.compile(r'(.+)_\d+_(\d+)')
        name_iter = iter(self.FMT.names._fields)
        for name in name_iter:
            match = template.findall(name)
            if len(match) == 0:
                eq |= getattr(self, name) == getattr(other, name)
            else:
                field_name, array_len = match[0]
                eq |= getattr(self, field_name) == getattr(other, field_name)

                # Skip the following names in the array
                [next(name_iter) for i in range(int(array_len)-1)]

        return eq

    @property
    def file(self):
        file = self._file()
        if file is None:
            raise RuntimeError('Parent blend file was freed')
        
        return file

    def tree(self, recursive=True, max_level=999):
        return self.file.tree(type(self).__name__, recursive, max_level)

class BlenderObjectFactory(object):
    """
        Object that reads blender structures from datablocks. A BlenderObjectFactory
        is created when the data types is accessed for the first time in a blend file.
        The BlenderObjectFactory is then cached because their creation can be quite expensive.

        A BlenderObjectFactory keeps a weakref to its parent blend file. If the parent file
        is closed or freed, all its methods will raise a RuntimeError

        The BlenderObjectFactory creates a new type from the blender structure definition,
        this type is then used to unpack the blender objects from raw data. For more information
        see the BlenderObject documentation.

        author: Gabriel Dube
    """
    # Cache for instanced factories. Dict of {VERSION: {CLASS_NAME: CLASS}}
    CACHE = {}

    @staticmethod
    def compile_fmt(fields):
        """
            Compile a list of BlenderFile.BlendStructField into a format string that can be passed
            to a Struct objet

            Author: Gabriel Dube
        """
        base_types = _BASE_TYPES
        fmt = ''
        fmt_names = []

        # names cannot start with an underscore
        def fix_name(n):
            if n.startswith("_"):
                return "f"+n
            else:
                return n

        for f in fields:
            t, count = f.type, str(f.count)
        
            if f.count > 1 and t != 'char':
                # A unique name must be generated for every item in an array that is not composed of chars
                # This is translated to a python list when the blender types is instanciated
                name = (fix_name(f.name+('_{}_{}'.format(i, count))) for i in range(f.count))
            else:
                name = (fix_name(f.name),)
                if not f.ptr and keyword.iskeyword(f.name):
                    # e.g. LaplacianSmoothModifierData.lambda -> .lambda_
                    name = (f.name + "_",)

            # If type is a pointer
            if f.ptr:
                fmt_names.extend(('ptr_'+n for n in name))
                fmt += count+'P'
                continue

            # If type is a base type
            if t in base_types:
                # Strings
                if t == 'char' and f.count > 1:
                    t = count+'s'
                else:
                    t = count+base_types[t]
                fmt_names.extend(name)
                fmt += t
                continue

            # If type is another structure
            fmt += (str(f.size)+'x')
        

        return fmt, fmt_names

    @staticmethod
    def _build_objects(file, struct):
        """
            Create the blender object for the factory.

            author: Gabriel Dube
        """
        base_types = _BASE_TYPES
        head = file.header
        arch, endian = head[1::]
        
        # Get cache
        version = file.header.version
        version_cache = BlenderObject.CACHE.get(version)
        if version_cache is None:
            version_cache = {}
            BlenderObject.CACHE[version] = version_cache
        
        # Get the name of the struct
        name = file.index.type_names[struct.index]

        # If type was cached, use the cached version
        obj = (version_cache.get(name) or (lambda: None) )()
        if obj is not None:
            return obj, obj.CLASSES

        # If type was not cached, create a new blender object type
        dependencies = []
        offset = 0
        
        # 1. Parse the raw fields data
        name, fields = file._export_struct(struct)
        
        # 2. Extract other blender objects types contained in this object (pointer fields types are ignored)
        #    The dependency contains the type, a slice to extract the child data from the parent data and the name to be used in the parent object
        for f, dna in zip(fields, struct.fields):
            if f.type not in base_types and not f.ptr:
                tmp_dna = file._struct_lookup(dna.index_type)
                dep = (BlenderObjectFactory._build_objects(file, tmp_dna)[0], slice(offset, offset+f.size), f.name)
                dependencies.append(dep)

            offset += f.size
        
        # 3. Compile a format string from the extracted fields and build a namedstruct to extract the raw data. See the BlenderObject constructor.
        fmt, fmt_names = BlenderObjectFactory.compile_fmt(fields)
        fmt_names = namedtuple(name, fmt_names, rename=True)
        fmt = (endian.value)+fmt.replace('P', arch.value)
        fmt = NamedStruct.from_namedtuple(fmt_names, fmt)
        
        # 4. Then build the type itself
        class_attrs = {'VERSION':version, 'FMT': fmt, 'CLASSES': dependencies}

        # Add pointer lookup descriptor to the type attributes
        for f in (f for f in fields if f.ptr): 
            class_attrs[f.name] = AddressLookup(f.name)

        obj = type(name, (BlenderObject,), class_attrs)
        version_cache[name] = ref(obj)

        return obj, tuple(dependencies)

    def __init__(self, file, type_name_index):
        self._file = ref(file)

        for index, struct_dna in enumerate(file.index.structures):
            if struct_dna.index == type_name_index:
                self.struct_dna = struct_dna
                self.sdna_index = index
                break

        dnafields = self.struct_dna.fields
        dnatypes = file.index.type_names

        # A type has a name if it has a ID type (always the first parameter)
        self.has_name = 'ID' in (dnatypes[ftype] for ftype, fname in dnafields)

        self.object, _ = BlenderObjectFactory._build_objects(file, self.struct_dna)
        self.object_name = file.index.type_names[self.struct_dna.index]
        
    def __len__(self):
        file = self.file
        blocks = file.blocks
        count = 0

        for block, offset in blocks:
            count += block.sdna == self.sdna_index

        return count

    def __repr__(self):
        file = self.file

        dna = self.struct_dna
        return "<BlenderObjectFactory for '{}' objects>".format(file.index.type_names[dna.index])

    def __iter__(self):
        file = self.file
        blocks = file.blocks

        for block, offset in blocks:
            if block.sdna == self.sdna_index:
                data = file._read_block(block, offset)
                yield self.object(self._file, data)
    
    @property
    def file(self):
        file = self._file()
        if file is None:
            raise RuntimeError('Parent blend file was freed')
        
        return file

    def find_by_name(self, name):
        """
            Find and build an object by name. If the object does not have a name,
            raise a BlenderFileReadException.

            author: Gabriel Dube
        """
        if not self.has_name:
            raise BlenderFileReadException('Object type do not have a name')

        name_bytes = name.encode()
        for obj in self:
            _name = obj.id.name
            if _name[2:_name.index(0)] == name_bytes:
                return obj

        raise KeyError('File do not have {} objects named \'{}\''.format(self.object_name, name))


class BlenderFile(object):
    """
        Parse a blender file and extract the contained assets

        Attributes:
            * handle - Underlying file object
            * header - Information about the whole file. version (major,minor,rev), arch (32/64bits) and endianess (little/big)
            * blocks - List of blender data block in the blend file
            * index  - List if all name, types and structures contained in the blend file
    
        author: Gabriel Dube
    """

    Arch   = Enum('Arch', (('X32', 'I'), ('X64', 'Q')), qualname='BlenderFile.Arch')
    Endian = Enum('Endian', (('Little', '<'), ('Big', '>')), qualname='BlenderFile.Endian')

    # Version structures
    VersionInfo   = namedtuple('VersionInfo', ('major', 'minor', 'rev'))
    BlendFileInfo = namedtuple('BlendFileInfo', ('version', 'arch', 'endian'))

    # Index structures
    BlendBlockHeader     = namedtuple('BlendBlockHeader', ('code', 'size', 'addr', 'sdna', 'count'))
    BlendStructFieldDNA  = namedtuple('BlendStructFieldDNA', ('index_type', 'index_name'))
    BlendStructDNA       = namedtuple('BlendStructDNA', ('index', 'fields'))
    BlendStructField     = namedtuple('BlendStructField', ('name', 'type', 'size', 'ptr', 'count'))
    BlendStruct          = namedtuple('BlendStruct', ('name', 'fields'))
    BlendIndex           = namedtuple('BlendIndex', ('field_names', 'type_names', 'type_sizes', 'structures'))

    @staticmethod
    def _blend_header_size(header):
        """Length of the file header: 12 (old) or the value given in the new
        header (e.g. 17 since Blender 5.0)."""
        if len(header) >= 9 and header[0:7] == b'BLENDER':
            _j = 7
            while _j < len(header) and 48 <= header[_j] <= 57:
                _j += 1
            if _j > 7:
                return int(header[7:_j])
        return 12

    @staticmethod
    def _blend_format_version(header):
        """File format version: 1 = new header (Blender >= 5.0), 0 = old."""
        if len(header) >= 10 and header[0:7] == b'BLENDER':
            _j = 7
            while _j < len(header) and 48 <= header[_j] <= 57:
                _j += 1
            if _j > 7 and header[_j:_j + 1] in (b'-', b'_'):
                return 1
        return 0

    @staticmethod
    def _parse_header(header):
        """
            Parse the header of a blender file and return the formatted data in a BlendFileInfo object.
            The passed header must be valid.

            Arguments:
                header - The header to parse as a byte string

            Return value: A BlendFileInfo object if successful, None otherwise.

            author: Gabriel Dube
        """
        if len(header) < 12 or header[0:7] != b'BLENDER':
            return None

        # New header (Blender >= 5.0):
        # "BLENDER" + <header size> + <pointer size> + <format version, 2 digits>
        #         + <endianness> + <version, 4 digits, e.g. 0503 = 5.3>
        _j = 7
        while _j < len(header) and 48 <= header[_j] <= 57:
            _j += 1
        if _j > 7 and header[_j:_j + 1] in (b'-', b'_') \
                and header[_j + 3:_j + 4] in (b'v', b'V') \
                and header[_j + 1:_j + 3].isdigit() \
                and header[_j + 4:_j + 8].isdigit():
            _arch = (BlenderFile.Arch.X64 if header[_j:_j + 1] == b'-'
                     else BlenderFile.Arch.X32)
            _endian = (BlenderFile.Endian.Little
                       if header[_j + 3:_j + 4] == b'v'
                       else BlenderFile.Endian.Big)
            _ver = int(header[_j + 4:_j + 8])
            return BlenderFile.BlendFileInfo(
                version=BlenderFile.VersionInfo(_ver // 100, _ver % 100, 0),
                arch=_arch, endian=_endian)

        if len(header) < 12:
            return None

        arch = header[7:8]
        endian = header[8:9]
        version = [x-48 for x in header[9:12]]

        if arch == b'-':
            arch = BlenderFile.Arch.X64
        elif arch == b'_':
            arch = BlenderFile.Arch.X32
        else:
            return None

        if endian == b'v':
            endian = BlenderFile.Endian.Little
        elif endian == b'V':
            endian = BlenderFile.Endian.Big
        else:
            return None

        version = BlenderFile.VersionInfo(*version)

        return BlenderFile.BlendFileInfo(version=version, arch=arch, endian=endian)

    def _struct_lookup(self, index):
        """
            Lookup for a struct definition in the blender file.
            Raise a BlenderFileReadException if index is not associated with a struct.

            author: Gabriel Dube
        """
        
        lookup = (s for s in self.index.structures if s.index == index)
        try:
            return next(lookup)
        except StopIteration:
            if index > len(self.index.type_names) or index < 0:
                msg = 'Type index {} is not valid for this blend file'.format(index)
            else:
                type_name = self.index.type_names[index]
                msg = 'Type {} is not associated with a structure'.format(type_name)

            raise BlenderFileReadException(msg)

    def _export_struct(self, struct):
        """
            Format a blender struct object fields in a human readable dict.
            This is used when creating blender object types

            If recursive is set to True, the function will also export the composed types of struct

            author: Gabriel Dube
        """        
        BlendStruct = BlenderFile.BlendStruct
        BlendStructField = BlenderFile.BlendStructField

        field_names = self.index.field_names
        type_names = self.index.type_names
        type_sizes = self.index.type_sizes

        ptr_size = 8 if self.header.arch == BlenderFile.Arch.X64 else 4

        struct_name = type_names[struct.index]
        struct_fields = []

        array_template = re.compile(r'\[(\d+)\]')

        for ftype, fname in struct.fields:
            name = field_names[fname]
            _type = type_names[ftype]
            size = type_sizes[ftype]

            is_ptr = name[0] == '*' or (name.startswith('(*') )
            is_array = name[-1] == ']'

            if name.startswith('(*'):
                # function pointer: (*name)(args)
                endp = name.find(')')
                name = name[2:endp] if endp>2 else 'func_ptr'
                is_ptr = True
                size = ptr_size
                is_array = False
                struct_fields.append(BlendStructField(name=name, type=_type, size=size, ptr=is_ptr, count=1))
                continue
            if is_ptr:
                name = name.lstrip('*')
                size = ptr_size

            if is_array:
                count = 1
                for v in array_template.findall(name):
                    count *= int(v)
                name = name[0:name.index('[')]
                size *= count
            else:
                count = 1

            struct_fields.append(BlendStructField(name=name, type=_type, size=size, ptr=is_ptr, count=count))

        return BlendStruct(name=struct_name, fields=tuple(struct_fields))

    def _fmt_strct(self, fmt):
        """
            Format a Struct format string to match the blender file endianess and pointer sizes.
            Author: Gabriel Dube
        """
        head = self.header
        return head.endian.value + (fmt.replace('P', head.arch.value))

    def _parse_index(self, head):
        """
            Parse the blender index and return the parsed data.
            The index has an unkown length, so it cannot be parsed in one shot

            Author: Gabriel Dube
        """
        def align():
            nonlocal offset
            tmp = offset%4
            offset += 0 if tmp==0 else 4-tmp


        Int = NamedStruct('Int', self._fmt_strct('i'), 'val')
        Short = NamedStruct('Short', self._fmt_strct('h'), 'val')
        BlendStructFieldDNA = NamedStruct.from_namedtuple(BlenderFile.BlendStructFieldDNA, self._fmt_strct('hh'))
        BlendStructDNA = BlenderFile.BlendStructDNA

        rewind_offset = self.handle.seek(0, 1)
        data = self.handle.read(head.size)
        if data[0:8] != b'SDNANAME':
            raise BlenderFileImportException('Malformed index')
        _cache = globals().setdefault("_INDEX_CACHE", {})
        _ckey = None
        try:
            import hashlib as _hl
            _ckey = _hl.blake2b(data, digest_size=16).digest()
            _hit = _cache.get(_ckey)
            if _hit is not None:
                self.handle.seek(rewind_offset, 0)
                return _hit
        except Exception:
            _ckey = None

        # Reading the blend file names
        offset = 8
        name_count = Int.unpack_from(data, offset).val
        field_names = [n.decode('utf-8') for n in data[offset+4::].split(b'\x00', name_count)[:-1]]

        # Reading the blend file types
        offset += sum((len(n) for n in field_names))+len(field_names)+4; align()         # Size of all names + size of all null char + name_count offset and Align the offset at 4 bytes
        if data[offset:offset+4] != b'TYPE':
            raise BlenderFileImportException('Malformed index')

        type_count = Int.unpack_from(data, offset+4).val
        type_names = [n.decode('utf-8') for n in data[offset+8::].split(b'\x00', type_count)[:-1]]

        # Reading the types length
        offset += sum((len(t) for t in type_names))+len(type_names)+8; align()
        if data[offset:offset+4] != b'TLEN':
            raise BlenderFileImportException('Malformed index')

        offset += 4
        type_data_length = Short.format.size * type_count
        type_sizes = (x.val for x in Short.iter_unpack(data[offset:offset+type_data_length]))

        # Reading structures information
        offset += type_data_length; align()
        if data[offset:offset+4] != b'STRC':
            raise BlenderFileImportException('Malformed index')

        offset += 8
        structures = []
        structure_count = Int.unpack_from(data, offset-4).val
        for _ in range(structure_count):
            structure_type_index = Short.unpack_from(data, offset).val

            field_count = Short.unpack_from(data, offset+2).val
            fields = []
            offset += 4
            for _ in range(field_count):
                fields.append(BlendStructFieldDNA.unpack_from(data, offset))
                offset += 4
            
            structures.append(BlendStructDNA(index=structure_type_index, fields=tuple(fields)))

        # Rewind the blend at the end of the block head
        self.handle.seek(rewind_offset, 0)

        _result = BlenderFile.BlendIndex(
            field_names=tuple(field_names),
            type_names=tuple(type_names),
            type_sizes=tuple(type_sizes),
            structures=tuple(structures)
        )
        if _ckey is not None:
            if len(_cache) > 8:
                _cache.clear()
            _cache[_ckey] = _result
        return _result


    def _parse_blocks(self):
        """
            Extract the file block headers from the file. 
            Return a list of extracted blocks and the index (aka SDNA) block

            Author: Gabriel Dube
        """
        handle = self.handle
        if getattr(self, 'blend_format_version', 0) >= 1:
            # Format v1 (Blender >= 5.0): 32-byte block header in this order:
            # code(4s), sdna(i32), addr(u64), length(u64), count(u64)
            _v1_fmt = self._fmt_strct('4siQQQ')
            header_block_size = struct.calcsize(_v1_fmt)
            def _unpack_head(buf):
                _c, _s, _a, _l, _n = struct.unpack(_v1_fmt, buf)
                return BlenderFile.BlendBlockHeader(_c, _l, _a, _s, _n)
        else:
            BlendBlockHeader = NamedStruct.from_namedtuple(BlenderFile.BlendBlockHeader, self._fmt_strct('4siPii'))
            header_block_size = BlendBlockHeader.format.size
            _unpack_head = BlendBlockHeader.unpack

        # Get the blend file size
        end = handle.seek(0, 2)
        handle.seek(getattr(self, 'header_size', 12), 0)

        blend_index = None
        end_found = False
        file_block_heads = []
        while end != handle.seek(0, 1) and not end_found:
            buf = handle.read(header_block_size)
            file_block_head = _unpack_head(buf)
            
            # DNA1 indicates the index block of the blend file
            # ENDB indicates the end of the blend file
            if file_block_head.code == b'DNA1':
                blend_index = self._parse_index(file_block_head)
            elif file_block_head.code == b'ENDB':
                end_found = True
            else:
                file_block_heads.append((file_block_head, handle.seek(0, 1)))

            handle.seek(file_block_head.size, 1)
        
        if blend_index is None:
            raise BlenderFileImportException('Could not find blend file index')

        if end_found == False:
            raise BlenderFileImportException('End of the blend file was not found')
        
        return tuple(file_block_heads), blend_index

    def _read_block(self, block, offset):
        """
            Read a block data and return it.

            Author: Gabriel Dube
        """
        handle = self.handle
        handle.seek(offset, 0)
        data = handle.read(block.size)
        return data 

    def _from_address(self, ptr):
        """
            Extract data from its old memory address. This is used in pointer fields lookup.
            If the pointer cannot be found raise a BlenderFileReadException

            Author: Gabriel Dube
        """
        block, offset  = None, None
        if self._by_address is None:
            self._by_address = {b.addr: (b, o) for b, o in self.blocks}
        block, offset = self._by_address.get(ptr, (None, None))

        if offset is None:
            raise BlenderFileReadException('Cannot find the address {} in the blend file'.format(hex(ptr)))

        struct = self.index.structures[block.sdna]
        block_data = self._read_block(block, offset)
        _tname = self.index.type_names[struct.index]
        # Blocks without a type have struct number 0, which is also the
        # number of a real struct before Blender 4.3.
        if block.sdna == 0 or _tname in _BASE_TYPES or len(struct.fields)==0:
            return block_data
        obj, _ = BlenderObjectFactory._build_objects(self, struct)
        if obj.FMT.format.size == 0:
            return block_data
        if block.count == 1:
            _o = obj(ref(self), block_data)
            _o._blk_off = offset
            return _o
        else:
            ref_self = ref(self)
            step = obj.FMT.format.size
            _lst = [obj(ref_self, block_data[x:x+step]) for x in range(0, block.size, step)]
            for _i, _o in enumerate(_lst):
                _o._blk_off = offset + _i * step
            return tuple(_lst)

    def _from_addresses(self, ptr_list):
        return [self._from_address(ptr) if ptr != 0 else None for ptr in ptr_list]

    @staticmethod
    def _get_file_handler(path):
        """`path` is a file name or the (decompressed) file content."""
        if isinstance(path, (bytes, bytearray, memoryview)):
            return io.BytesIO(path)
        return open(path, 'rb')

    def __init__(self, blend_file_name):
        handle = self._get_file_handler(blend_file_name)

        _raw_head = handle.read(64)
        header = BlenderFile._parse_header(_raw_head)
        if header is None:
            raise BlenderFileImportException('Bad file header')

        self.header = header
        self.header_size = BlenderFile._blend_header_size(_raw_head)
        self.blend_format_version = BlenderFile._blend_format_version(_raw_head)
        self.handle = handle
        self._by_address = None
        self.blocks, self.index = self._parse_blocks()

        if BlenderObjectFactory.CACHE.get(header.version) is None:
            BlenderObjectFactory.CACHE[header.version] = {}

    def list(self, factory_name):
        """
            Creates or get a cached version of a blender type factory. A BlenderObjectFactory
            offers a pythonic interface to read blend file data of a certain type. For more information see BlenderObjectFactory

            Arguments:
                factory_name: Name of the data type to load. Ex: 'Scene'

            author: Gabriel Dube
        """
        version = self.header.version
        factories = BlenderObjectFactory.CACHE.get(version)

        # If the factory was already created
        fact = (factories.get(factory_name) or (lambda:None))()
        if fact is not None:
            return fact

        # Factory creation
        try:
            fact = BlenderObjectFactory(self, self.index.type_names.index(factory_name))
            factories[factory_name] = ref(fact)
            return fact
        except ValueError:
            raise BlenderFileReadException('Data type {} could not be found in the blend file'.format(factory_name))

    def tree(self, type_name, recursive=True, max_level=999):
        """
            Return a representation of the struct. Useful when looking for attributes in a struct

            author: Gabriel Dube
        """
        def field_lookup(struct, indent_level=0):
            indent = '    '*indent_level
            fields = ''
            for ftype, fname in struct.fields:
                type_name, field_name = type_names[ftype], field_names[fname]
                fields += indent+'|-- {} {}'.format(type_name, field_name)+'\n'
                if recursive and indent_level < max_level:
                    if ftype in struct_indexes and not '*' in field_name:
                        fields += field_lookup(self._struct_lookup(ftype), indent_level+1)

            return fields


        field_names = self.index.field_names
        type_names = self.index.type_names
        struct_indexes = [s.index for s in self.index.structures]
        
        type_index = type_names.index(type_name)
        dna = self._struct_lookup(type_index)

        repr = '{} ({})\n'.format(type_name, self.header.version)
        repr += field_lookup(dna)

        return repr

    def list_structures(self):
        names = []
        types = self.index.type_names
        for s in self.index.structures:
            names.append(types[s.index])

        return sorted(names)

    def close(self):
        self.handle.close()



# ======================================================================

# Exporter: .blend -> bpy code

# ======================================================================

import sys
import os
import argparse
import base64
import errno
import gzip
import secrets
import struct
import math
import gc
import json
import threading
import unicodedata
import warnings
from array import array

__version__ = "1.8.0"

warnings.filterwarnings("ignore")

# (tinyblend is embedded above in this all-in-one file)


class BlendExportError(Exception):
    pass


def _env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------

def safe_get(obj, attr, default=None):
    if obj is None:
        return default
    try:
        return getattr(obj, attr)
    except Exception:
        return default


# Data-block types as drivers and actions name them, by their short code
ID_TYPES = {
    "AC": "ACTION", "AR": "ARMATURE", "BR": "BRUSH", "CF": "CACHEFILE",
    "CA": "CAMERA", "GR": "COLLECTION", "CU": "CURVE", "CV": "CURVES",
    "VF": "FONT", "GD": "GREASEPENCIL", "GP": "GREASEPENCIL_V3",
    "IM": "IMAGE", "KE": "KEY", "LT": "LATTICE", "LA": "LIGHT",
    "LP": "LIGHT_PROBE", "LS": "LINESTYLE", "MS": "MASK", "MA": "MATERIAL",
    "ME": "MESH", "MB": "META", "MC": "MOVIECLIP", "NT": "NODETREE",
    "OB": "OBJECT", "PA": "PARTICLE", "PT": "POINTCLOUD", "SC": "SCENE",
    "SO": "SOUND", "SK": "SPEAKER", "TX": "TEXT", "TE": "TEXTURE",
    "VO": "VOLUME", "WO": "WORLD"}


def _id_type(code, default="OBJECT"):
    code = int_val(code)
    return ID_TYPES.get(chr(code & 255) + chr(code >> 8 & 255), default)


def has_fake_user(block):
    return bool(int_val(safe_get(safe_get(block, "id"), "flag")) & 512)


def one_line(text):
    """Replace line breaks and other control characters by spaces."""
    return "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c
                   for c in text)


def ptr_of(obj, attr):
    v = safe_get(obj, "ptr_" + attr, 0)
    return v if isinstance(v, int) else 0


def byte_val(v):
    """tinyblend returns char fields as bytes of length 1, uchar as int."""
    if isinstance(v, bytes):
        return v[0] if len(v) == 1 else v
    return v


def int_val(v, default=0):
    v = byte_val(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    return default


def cstr(v):
    """bytes (char array) -> str up to the first null byte."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.split(b"\x00")[0].decode("utf-8", "replace")
    if isinstance(v, bytearray):
        return bytes(v).split(b"\x00")[0].decode("utf-8", "replace")
    if isinstance(v, int):
        return chr(v) if 0 < v < 128 else ""
    return str(v)


def _some(names, limit=5):
    """The first names for a message."""
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(f"'{n}'" for n in names[:limit]) + more


def id_field_name(idobj):
    """Name from an ID field (2 characters ID prefix + name + padding)."""
    if idobj is None:
        return None
    raw = safe_get(idobj, "name")
    if isinstance(raw, bytes):
        s = raw.split(b"\x00")[0].decode("utf-8", "replace")
        return s[2:] if len(s) >= 2 else s
    if isinstance(raw, str):
        return raw[2:] if len(raw) >= 2 else raw
    return None


def obj_name(obj):
    """Name of a data-block (object with a nested ID field, or directly)."""
    if obj is None:
        return None
    idf = safe_get(obj, "id")
    if idf is not None and safe_get(idf, "name") is not None:
        n = id_field_name(idf)
        if n is not None:
            return n
    raw = safe_get(obj, "name")
    if isinstance(raw, (bytes, str)):
        return cstr(raw)
    return None


_FNUM_CACHE = {}


def fnum(x):
    try:
        xf = float(x)
    except Exception:
        return "0.0"
    if math.isnan(xf):
        return "0.0"
    if math.isinf(xf):
        return 'float("inf")' if xf > 0 else 'float("-inf")'
    if xf == 0.0:
        return "0"
    hit = _FNUM_CACHE.get(xf)
    if hit is not None:
        return hit
    result = None
    try:
        # float32 values (almost all geometry): the shortest text that gives
        # exactly the same value after rounding to float32. Blender stores
        # geometry as float32, so the result stays exact and the .py small
        # ("30" instead of "3e+01", "0" instead of "0.0"). Integers are fine
        # for bpy: from_pydata and float properties convert them.
        packed = struct.pack("<f", xf)
        if struct.unpack("<f", packed)[0] == xf:
            cands = []
            if xf == int(xf) and abs(xf) < 1e15:
                cands.append(str(int(xf)))
            for prec in range(1, 10):
                cands.append(format(xf, ".%dg" % prec))
            for s in sorted(set(cands), key=len):
                try:
                    if struct.pack("<f", float(s)) == packed:
                        result = s
                        break
                except Exception:
                    continue
    except Exception:
        pass
    if result is None:
        result = repr(xf)
    if len(_FNUM_CACHE) > 262144:
        _FNUM_CACHE.clear()
    _FNUM_CACHE[xf] = result
    return result


def _mesh_geom_key(info):
    """Hash of the geometry (vertices and polygons): the same geometry is
    written only once."""
    import hashlib
    h = hashlib.blake2b(digest_size=16)
    for v in info["verts"]:
        h.update(struct.pack("<3f", float(v[0]), float(v[1]), float(v[2])))
    for p in (info["polys"] or []):
        h.update(struct.pack("<%di" % len(p), *[int(i) for i in p]))
        h.update(b";")
    return h.digest()


def _default_uvs(operator, verts, polys, uvs):
    """Are these the UVs that the operator creates by itself?"""
    top = max(v[2] for v in verts)
    size = max(max(abs(v[0]), abs(v[1])) for v in verts) or 1.0
    radius = {}  # per height
    for x, y, z in verts:
        radius[round(z, 4)] = max(radius.get(round(z, 4), 0),
                                  math.hypot(x, y))
    wide = max(radius.values()) or 1.0
    turns = {round(math.atan2(y, x) / (2 * math.pi) % 1, 4) % 1 for x, y, _z in verts
             if math.hypot(x, y) > 1e-4 * wide}
    count = max(1, len(turns))  # the seam lies on a whole segment
    pointed = operator == "primitive_cone_add" and min(radius.values()) < 1e-4
    minor = (max(math.hypot(x, y) for x, y, _z in verts)
             - min(math.hypot(x, y) for x, y, _z in verts)) / 2
    corner = 0
    for face in polys:
        points = [verts[i] for i in face]
        given = uvs[corner:corner + len(face)]
        corner += len(face)
        low, high = min(p[2] for p in points), max(p[2] for p in points)
        level = high - low < 1e-5 * max(1.0, wide)
        if max(u for u, _v in given) - min(u for u, _v in given) > 0.5 \
                and operator in ("primitive_uv_sphere_add",
                                 "primitive_torus_add"):
            return False
        for (x, y, z), (u, v) in zip(points, given):
            r = math.hypot(x, y)
            turn = math.atan2(y, x) / (2 * math.pi)
            if operator == "primitive_plane_add":
                want = 0.5 + x / size / 2, 0.5 + y / size / 2
            elif operator == "primitive_circle_add":
                want = 0.5 + x / wide / 2, 0.5 + y / wide / 2
            elif operator == "primitive_cube_add":
                side = 0.125 if z > 0 else -0.125
                if level:
                    left = x < 0
                    want = (0.5 + (3 if left else 1) * side,
                            0.75 if y < 0 else 0.5)
                elif max(p[1] for p in points) == min(p[1] for p in points):
                    want = 0.5 + side, ((0.25 if x < 0 else 0.5) if y > 0
                                        else (1.0 if x < 0 else 0.75))
                else:
                    want = 0.5 + side, ((0.0 if y < 0 else 0.25) if x < 0
                                        else (0.75 if y < 0 else 0.5))
            elif operator in ("primitive_cylinder_add", "primitive_cone_add"):
                if level or pointed:
                    ring = wide if pointed else radius[round(z, 4)] or wide
                    want = ((0.25 if not level or z == top else 0.75)
                            + 0.24 * x / ring, 0.25 + 0.24 * y / ring)
                else:
                    want = turn + 0.75, 0.5 if z == low else 1.0
                    if abs(u - want[0]) > 0.5:
                        want = want[0] + round(u - want[0]), want[1]
            elif operator == "primitive_uv_sphere_add":
                want = turn + count * 3 // 4 / count - 0.25, \
                    1 - math.acos(max(-1, min(1, z / top))) / math.pi
                if r < 1e-4 * wide:
                    others = [c[0] for c, p in zip(given, points)
                              if math.hypot(p[0], p[1]) >= 1e-4 * wide]
                    want = sum(others) / len(others), want[1]
            elif operator == "primitive_torus_add":
                want = turn + (count + 1) // 2 / count, 0.5 + math.atan2(
                    z, r - (wide - minor)) / (2 * math.pi)
            else:
                return False
            if operator in ("primitive_uv_sphere_add", "primitive_torus_add"):
                want = want[0] + round(u - want[0]), want[1]
                if operator == "primitive_torus_add":
                    want = want[0], want[1] + round(v - want[1])
            if abs(u - want[0]) > 2e-3 or abs(v - want[1]) > 2e-3:
                return False
    return True


class _Pairs:
    """List of (u, v) in little memory: a big mesh has millions of them."""
    __slots__ = ("values",)

    def __init__(self, values):
        self.values = values

    def __len__(self):
        return len(self.values) // 2

    def __iter__(self):
        numbers = iter(self.values)
        return zip(numbers, numbers)

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, step = key.indices(len(self))
            if step == 1:
                part = iter(self.values[start * 2:max(start, stop) * 2])
                return list(zip(part, part))
            return [self[i] for i in range(start, stop, step)]
        if key < 0:
            key += len(self)
        if not 0 <= key < len(self):
            raise IndexError(key)
        return self.values[key * 2], self.values[key * 2 + 1]


class _NoGC:
    """Millions of small objects without cycles: looking for garbage among
    them again and again would take longer than the work itself."""
    active, lock = 0, threading.Lock()

    def __enter__(self):
        with self.lock:
            if not _NoGC.active and gc.isenabled():
                gc.disable()
            _NoGC.active += 1

    def __exit__(self, *_error):
        with self.lock:
            _NoGC.active -= 1
            if not _NoGC.active:
                gc.enable()


def _edge_collapse_decimate(verts, polys, mat_idx, sharp, uv_layers, target,
                              time_budget=10.0):
    """Edge-collapse decimation (quality path).

    Repeatedly collapses the shortest edge into its midpoint. An edge is
    only collapsed when it is not a barrier: material islands that only
    touch at the edge, sharp/non-sharp transitions, UV seams on shared
    faces and topology violations (link condition) all block the collapse,
    and a collapse is rolled back when it would flip a face normal or
    degenerate a face that does not contain the edge. Returns
    (verts, polys, mat_idx, sharp, uv_layers) at <= target vertices, or
    a partial result above target when the time budget runs out
    (caller finishes with grid clustering), or None when nothing could
    be collapsed."""
    import heapq as _hq
    n = len(verts)
    for _p in polys:
        for _v in _p:
            if not (0 <= _v < n):
                return None
    pos = [[float(v[0]), float(v[1]), float(v[2])] for v in verts]
    faces = [list(p) for p in polys]
    face_alive = [True] * len(faces)
    offsets = [0]
    for _p in polys:
        offsets.append(offsets[-1] + len(_p))
    rebuild_uv = bool(uv_layers) and all(
        len(uv) == offsets[-1] for _nm, uv in uv_layers)
    nlayers = len(uv_layers) if rebuild_uv else 0
    faces_uv = None
    if rebuild_uv:
        faces_uv = []
        for fi, p in enumerate(polys):
            base = offsets[fi]
            faces_uv.append([[uv_layers[li][1][base + ci]
                              for li in range(nlayers)]
                             for ci in range(len(p))])
    mat_of = mat_idx if (mat_idx is not None and len(mat_idx) == len(polys)) else None
    sharp_of = sharp if (sharp is not None and len(sharp) == len(polys)) else None
    vert_faces = [set() for _ in range(n)]
    for fi, p in enumerate(faces):
        for v in p:
            vert_faces[v].add(fi)
    alive = [True] * n
    rep = list(range(n))
    version = [0] * n
    alive_count = n

    def _neighbors(v):
        s = set()
        for fi in vert_faces[v]:
            if face_alive[fi]:
                s.update(faces[fi])
        s.discard(v)
        return s

    def _cost(a, b):
        dx = pos[a][0] - pos[b][0]
        dy = pos[a][1] - pos[b][1]
        dz = pos[a][2] - pos[b][2]
        return dx * dx + dy * dy + dz * dz

    def _normal(fi):
        f = faces[fi]
        ax = ay = az = 0.0
        m = len(f)
        for k in range(m):
            p1 = pos[f[k]]
            p2 = pos[f[(k + 1) % m]]
            ax += (p1[1] - p2[1]) * (p1[2] + p2[2])
            ay += (p1[2] - p2[2]) * (p1[0] + p2[0])
            az += (p1[0] - p2[0]) * (p1[1] + p2[1])
        return ax, ay, az

    def _barrier(a, b):
        shared = [fi for fi in vert_faces[a]
                  if face_alive[fi] and b in faces[fi]]
        if not shared or len(shared) > 2:
            return True
        if mat_of is not None:
            ma = {mat_of[fi] for fi in vert_faces[a]
                  if face_alive[fi] and b not in faces[fi]}
            mb = {mat_of[fi] for fi in vert_faces[b]
                  if face_alive[fi] and a not in faces[fi]}
            if ma and mb and not (ma & mb):
                return True
        if sharp_of is not None:
            sa = any(sharp_of[fi] for fi in vert_faces[a] if face_alive[fi])
            sb = any(sharp_of[fi] for fi in vert_faces[b] if face_alive[fi])
            if sa != sb:
                return True
        common = (_neighbors(a) & _neighbors(b)) - {a, b}
        if common:
            efv = set()
            for fi in shared:
                efv.update(faces[fi])
            efv.discard(a)
            efv.discard(b)
            if not common <= efv:
                return True
        if faces_uv is not None:
            for fi in shared:
                f = faces[fi]
                ua = faces_uv[fi][f.index(a)]
                ub = faces_uv[fi][f.index(b)]
                for li in range(nlayers):
                    if (abs(ua[li][0] - ub[li][0]) > 0.5
                            or abs(ua[li][1] - ub[li][1]) > 0.5):
                        return True
        return False

    def _try_collapse(a, b):
        affected = {fi for fi in (vert_faces[a] | vert_faces[b])
                    if face_alive[fi]}
        before = {}
        for fi in affected:
            nx, ny, nz = _normal(fi)
            before[fi] = (nx, ny, nz, (nx * nx + ny * ny + nz * nz) ** 0.5)
        snap = {}
        for fi in affected:
            snap[fi] = (list(faces[fi]),
                        [list(c) for c in faces_uv[fi]] if faces_uv else None)
        snap_posa = list(pos[a])
        # Shared-face average UV (interpolation target for moved corners)
        shared_uv = None
        if faces_uv is not None:
            acc = [[0.0, 0.0] for _ in range(nlayers)]
            cnt = 0
            for fi in affected:
                f = faces[fi]
                if a in f and b in f:
                    ia = f.index(a)
                    ib = f.index(b)
                    for li in range(nlayers):
                        acc[li][0] += 0.5 * (faces_uv[fi][ia][li][0]
                                              + faces_uv[fi][ib][li][0])
                        acc[li][1] += 0.5 * (faces_uv[fi][ia][li][1]
                                              + faces_uv[fi][ib][li][1])
                    cnt += 1
            if cnt:
                shared_uv = [[x / cnt, y / cnt] for x, y in acc]
        for fi in affected:
            for v in snap[fi][0]:
                vert_faces[v].discard(fi)
        pos[a] = [0.5 * (pos[a][i] + pos[b][i]) for i in range(3)]
        bad = False
        for fi in affected:
            f = snap[fi][0]
            has_a = a in f
            has_b = b in f
            newf = []
            newuv = [] if faces_uv is not None else None
            for ci, v in enumerate(f):
                nv = a if v == b else v
                if newf and newf[-1] == nv:
                    continue
                newf.append(nv)
                if faces_uv is not None:
                    if v == b and shared_uv is not None:
                        if has_a:
                            newuv.append([list(shared_uv[li])
                                          for li in range(nlayers)])
                        else:
                            bu = snap[fi][1][ci]
                            newuv.append([[0.5 * (bu[li][0] + shared_uv[li][0]),
                                           0.5 * (bu[li][1] + shared_uv[li][1])]
                                          for li in range(nlayers)])
                    else:
                        newuv.append(snap[fi][1][ci])
            if len(newf) > 1 and newf[0] == newf[-1]:
                newf.pop()
                if newuv is not None:
                    newuv.pop()
            faces[fi] = newf
            if faces_uv is not None:
                faces_uv[fi] = newuv
            if len(newf) < 3 or len(set(newf)) < len(newf):
                if has_a and has_b:
                    face_alive[fi] = False
                else:
                    bad = True
                    break
        if not bad:
            for fi in affected:
                if face_alive[fi]:
                    nx, ny, nz = _normal(fi)
                    bb = before[fi]
                    if bb[3] > 1e-12 and (bb[0] * nx + bb[1] * ny
                                          + bb[2] * nz) < 0:
                        bad = True
                        break
        if bad:
            pos[a] = snap_posa
            for fi in affected:
                face_alive[fi] = True
                faces[fi] = snap[fi][0]
                if faces_uv is not None:
                    faces_uv[fi] = snap[fi][1]
                for v in faces[fi]:
                    vert_faces[v].add(fi)
            return False
        for fi in affected:
            if face_alive[fi]:
                for v in faces[fi]:
                    vert_faces[v].add(fi)
        return True

    heap = []
    _seen = set()
    for p in faces:
        m = len(p)
        for k in range(m):
            a, b = p[k], p[(k + 1) % m]
            if a == b:
                continue
            e = (a, b) if a < b else (b, a)
            if e in _seen:
                continue
            _seen.add(e)
            _hq.heappush(heap, (_cost(e[0], e[1]), e[0], e[1], 0, 0))
    import time as _time
    _deadline = _time.time() + time_budget
    pops = 0
    pop_limit = 40 * n + 200000
    while heap and alive_count > target and pops < pop_limit:
        pops += 1
        if (pops & 1023) == 0 and _time.time() > _deadline:
            break
        _c, a, b, va, vb = _hq.heappop(heap)
        if not (alive[a] and alive[b]):
            continue
        if va != version[a] or vb != version[b]:
            if b in _neighbors(a):
                _hq.heappush(heap, (_cost(a, b), a, b, version[a], version[b]))
            continue
        if _barrier(a, b):
            continue
        if not _try_collapse(a, b):
            continue
        alive[b] = False
        rep[b] = a
        alive_count -= 1
        version[a] += 1
        version[b] += 1
        for w in _neighbors(a):
            if w == a or not alive[w]:
                continue
            e = (a, w) if a < w else (w, a)
            _hq.heappush(heap, (_cost(e[0], e[1]), e[0], e[1],
                                version[e[0]], version[e[1]]))
    if alive_count >= n:
        return None
    remap = {}
    new_verts = []
    for v in range(n):
        if alive[v]:
            remap[v] = len(new_verts)
            new_verts.append(tuple(pos[v]))
    if not new_verts:
        return None
    new_polys = []
    new_mat = [] if mat_of is not None else None
    new_sharp = [] if sharp_of is not None else None
    new_uv_flat = [[] for _ in range(nlayers)] if rebuild_uv else []
    for fi in range(len(faces)):
        if not face_alive[fi]:
            continue
        f = faces[fi]
        if len(f) < 3 or len(set(f)) < len(f):
            continue
        if any(v not in remap for v in f):
            continue
        new_polys.append([remap[v] for v in f])
        if new_mat is not None:
            new_mat.append(mat_of[fi])
        if new_sharp is not None:
            new_sharp.append(sharp_of[fi])
        if rebuild_uv:
            for cu in faces_uv[fi][:len(f)]:
                for li in range(nlayers):
                    new_uv_flat[li].append(cu[li])
    if not new_polys:
        return None
    new_uv_layers = ([(uv_layers[li][0], new_uv_flat[li])
                      for li in range(nlayers)] if rebuild_uv else [])
    return (new_verts, new_polys, new_mat, new_sharp, new_uv_layers)


def _decimate_geometry(verts, polys, mat_idx, sharp, uv_layers, target):
    """Decimation entry point: edge-collapse when the mesh is small
    enough and the result preserves all materials, otherwise the
    grid-clustering path (with material restoration)."""
    n = len(verts or [])
    if not verts or not polys or target is None:
        return verts, polys, mat_idx, sharp, uv_layers
    target = int(target)
    if target < 4 or n <= target:
        return verts, polys, mat_idx, sharp, uv_layers
    if n <= 250000 and n <= target * 12:
        try:
            res = _edge_collapse_decimate(
                verts, polys, mat_idx, sharp, uv_layers, target,
                time_budget=12.0)
        except Exception:
            res = None
        if res is not None:
            _nv, _np, _nm, _ns, _nuv = res
            if len(_nv) > target:
                # The time budget ended before the target was reached: the
                # partial result is much better than the original mesh, so
                # clustering continues quickly from there.
                return _decimate_cluster(_nv, _np, _nm, _ns, _nuv, target)
            _mat_ok = True
            if mat_idx:
                _mat_ok = set(mat_idx) <= set(_nm or [])
            _face_ok = len(_np) >= max(3, int(0.005 * len(polys)))
            if _mat_ok and _face_ok:
                return res
    return _decimate_cluster(verts, polys, mat_idx, sharp, uv_layers, target)


def _decimate_cluster(verts, polys, mat_idx, sharp, uv_layers, target):
    """Smart vertex reduction by grid clustering.

    Vertices inside the same 3D grid cell are merged into one (centroid).
    The overall shape/look is preserved while the vertex/face count drops
    close to the target. Material indices, sharp flags and per-loop UVs
    are carried over for the kept faces (first corner wins per merged
    corner). If clustering degenerates (thin/spread geometry where almost
    every face collapses), fall back to keeping the largest faces within
    the vertex budget. Material indices that vanish entirely through the
    reduction are restored onto a neighbouring kept face.
    Returns (verts, polys, mat_idx, sharp, uv_layers)."""
    n = len(verts or [])
    if not verts or not polys or target is None:
        return verts, polys, mat_idx, sharp, uv_layers
    target = int(target)
    if target < 4 or n <= target:
        return verts, polys, mat_idx, sharp, uv_layers
    xs = [float(v[0]) for v in verts]
    ys = [float(v[1]) for v in verts]
    zs = [float(v[2]) for v in verts]
    mnx, mxx = min(xs), max(xs)
    mny, mxy = min(ys), max(ys)
    mnz, mxz = min(zs), max(zs)
    extent = max(mxx - mnx, mxy - mny, mxz - mnz)
    if extent <= 0:
        return verts, polys, mat_idx, sharp, uv_layers
    cell = extent * (target / float(n)) ** (1.0 / 3.0)
    if cell <= 0:
        cell = extent * 0.01
    assign = [0] * n
    centroids = []
    best = None
    for _try in range(14):
        cmap = {}
        sums = []
        assign = [0] * n
        for i in range(n):
            key = (int((xs[i] - mnx) / cell), int((ys[i] - mny) / cell),
                   int((zs[i] - mnz) / cell))
            j = cmap.get(key)
            if j is None:
                j = len(sums)
                cmap[key] = j
                sums.append([0.0, 0.0, 0.0, 0])
            assign[i] = j
            s = sums[j]
            s[0] += xs[i]
            s[1] += ys[i]
            s[2] += zs[i]
            s[3] += 1
        centroids = [(s[0] / s[3], s[1] / s[3], s[2] / s[3]) for s in sums]
        count = len(sums)
        if count == 0:
            return verts, polys, mat_idx, sharp, uv_layers
        if count <= target and (best is None or count > best[0]):
            best = (count, list(assign), list(centroids))
        if target * 0.85 <= count <= target:
            break
        cell *= (count / float(target)) ** 0.5
        if cell <= 0:
            break
    if best is not None:
        assign = best[1]
        centroids = best[2]
    offsets = [0]
    for _p in polys:
        offsets.append(offsets[-1] + len(_p))
    rebuild_uv = bool(uv_layers) and all(
        len(uv) == offsets[-1] for _nm, uv in uv_layers)

    def _face_area(_fi, _src):
        _ax = _ay = _az = 0.0
        _poly = polys[_fi]
        _m = len(_poly)
        for _k in range(_m):
            _v1 = _src[_poly[_k]]
            _v2 = _src[_poly[(_k + 1) % _m]]
            _ax += (_v1[1] - _v2[1]) * (_v1[2] + _v2[2])
            _ay += (_v1[2] - _v2[2]) * (_v1[0] + _v2[0])
            _az += (_v1[0] - _v2[0]) * (_v1[1] + _v2[1])
        return 0.5 * ((_ax * _ax + _ay * _ay + _az * _az) ** 0.5)

    new_uv = [[] for _ in uv_layers] if rebuild_uv else []
    raw_polys = []
    kept = []
    seen = set()
    for fi, poly in enumerate(polys):
        base = offsets[fi]
        npoly = []
        nloops = []
        prev = None
        valid = True
        for k, vi in enumerate(poly):
            if not (0 <= vi < n):
                valid = False
                break
            c = assign[vi]
            if c != prev:
                npoly.append(c)
                nloops.append(base + k)
                prev = c
        if npoly and npoly[0] == npoly[-1]:
            npoly.pop()
            nloops.pop()
        # Blender does not allow a vertex twice in a face
        if not valid or len(npoly) < 3 or len(set(npoly)) < len(npoly):
            continue
        key = tuple(sorted(npoly))  # faces on top of each other
        if key in seen:
            continue
        seen.add(key)
        raw_polys.append(npoly)
        kept.append(fi)
        if rebuild_uv:
            for li in nloops:
                for uvi, (_nm, uv) in enumerate(uv_layers):
                    new_uv[uvi].append(uv[li])
    # Use the clustering result if it is good enough (enough faces, vertex
    # budget kept); otherwise pick the largest faces within the budget.
    _min_faces = max(3, int(0.01 * len(polys)))
    vert_new = None
    new_verts = new_polys = new_mat = new_sharp = new_uv_layers = None
    if len(raw_polys) >= _min_faces:
        remap = {}
        _cverts = []
        _cpolys = []
        for npoly in raw_polys:
            fp = []
            for c in npoly:
                j = remap.get(c)
                if j is None:
                    j = len(_cverts)
                    remap[c] = j
                    _cverts.append(centroids[c])
                fp.append(j)
            _cpolys.append(fp)
        if len(_cverts) <= target:
            new_verts = _cverts
            new_polys = _cpolys
            new_mat = ([mat_idx[i] for i in kept]
                       if mat_idx is not None and len(mat_idx) == len(polys) else None)
            new_sharp = ([sharp[i] for i in kept]
                         if sharp is not None and len(sharp) == len(polys) else None)
            new_uv_layers = ([(nm, new_uv[i]) for i, (nm, _uv) in enumerate(uv_layers)]
                             if rebuild_uv else [])
            vert_new = [remap.get(assign[v]) for v in range(n)]
    if vert_new is None:
        # Fallback: largest faces first until the vertex budget is used up
        new_uv = [[] for _ in uv_layers] if rebuild_uv else []
        _order = sorted(range(len(polys)), key=lambda _fi: -_face_area(_fi, verts))
        _used = {}
        _sel = []
        _sel_polys = []
        for _fi in _order:
            _poly = polys[_fi]
            if len(_poly) < 3 or len(set(_poly)) < 3:
                continue
            if not all(0 <= _vi < n for _vi in _poly):
                continue
            _need = sum(1 for _vi in set(_poly) if _vi not in _used)
            if len(_used) + _need > target:
                continue
            _fp = []
            _loops = []
            _prev = None
            for _k, _vi in enumerate(_poly):
                _nv = _used.get(_vi)
                if _nv is None:
                    _nv = len(_used)
                    _used[_vi] = _nv
                if _nv != _prev:
                    _fp.append(_nv)
                    _loops.append(_k)
                    _prev = _nv
            if len(_fp) < 3:
                continue
            _sel.append(_fi)
            _sel_polys.append(_fp)
            if rebuild_uv:
                for _k in _loops:
                    for _uvi, (_nm, _uv) in enumerate(uv_layers):
                        new_uv[_uvi].append(_uv[offsets[_fi] + _k])
            if len(_used) >= target:
                break
        if not _sel:
            return verts, polys, mat_idx, sharp, uv_layers
        new_verts = [verts[_v] for _v in _used]
        new_polys = _sel_polys
        new_mat = ([mat_idx[_i] for _i in _sel]
                   if mat_idx is not None and len(mat_idx) == len(polys) else None)
        new_sharp = ([sharp[_i] for _i in _sel]
                     if sharp is not None and len(sharp) == len(polys) else None)
        new_uv_layers = ([(nm, new_uv[i]) for i, (nm, _uv) in enumerate(uv_layers)]
                         if rebuild_uv else [])
        vert_new = [_used.get(_v) for _v in range(n)]
    # Keep all material indices: small parts (e.g. fence posts with their own
    # material) disappear when their faces collapse onto clusters of other
    # materials. For each index lost this way, give an existing face, whose
    # material is used several times, that index. This keeps all materials with
    # little visible error.
    if new_mat is not None and mat_idx:
        _present = set(new_mat)
        _missing = [_m for _m in set(mat_idx) if _m not in _present]
        if _missing:
            _face_at = {}
            for _j, _p in enumerate(new_polys):
                _face_at.setdefault(tuple(_p), _j)
            _counts = {}
            for _m in new_mat:
                _counts[_m] = _counts.get(_m, 0) + 1

            def _cand(_fi):
                _out = []
                _prev = None
                for _vi in polys[_fi]:
                    if not (0 <= _vi < n):
                        return None
                    _nv = vert_new[_vi]
                    if _nv is None:
                        return None
                    if _nv != _prev:
                        _out.append(_nv)
                        _prev = _nv
                return _out if len(_out) >= 3 else None

            for _m in _missing:
                _best_j = None
                _best_len = -1
                for _fi in range(len(polys)):
                    if mat_idx[_fi] != _m:
                        continue
                    _cp = _cand(_fi)
                    if _cp is None:
                        continue
                    _j = _face_at.get(tuple(_cp))
                    if _j is None:
                        continue
                    if _counts.get(new_mat[_j], 0) <= 1:
                        continue
                    if len(_cp) > _best_len:
                        _best_len = len(_cp)
                        _best_j = _j
                if _best_j is None:
                    # No exact candidate: recolor the kept face that is closest
                    # to the largest lost face of this material.
                    _src_fi = None
                    _src_area = -1.0
                    for _fi in range(len(polys)):
                        if mat_idx[_fi] != _m:
                            continue
                        _a = _face_area(_fi, verts)
                        if _a > _src_area:
                            _src_area = _a
                            _src_fi = _fi
                    if _src_fi is not None:
                        _sp = polys[_src_fi]
                        _src_c = tuple(
                            sum(float(verts[_v][_ax]) for _v in _sp) / len(_sp)
                            for _ax in range(3))
                        _bd = None
                        for _j, _p in enumerate(new_polys):
                            if _counts.get(new_mat[_j], 0) <= 1:
                                continue
                            _cx = sum(new_verts[_v][0] for _v in _p) / len(_p)
                            _cy = sum(new_verts[_v][1] for _v in _p) / len(_p)
                            _cz = sum(new_verts[_v][2] for _v in _p) / len(_p)
                            _d = ((_cx - _src_c[0]) ** 2
                                  + (_cy - _src_c[1]) ** 2
                                  + (_cz - _src_c[2]) ** 2)
                            if _bd is None or _d < _bd:
                                _bd = _d
                                _best_j = _j
                if _best_j is not None:
                    _counts[new_mat[_best_j]] -= 1
                    new_mat[_best_j] = _m
                    _counts[_m] = _counts.get(_m, 0) + 1
    return new_verts, new_polys, new_mat, new_sharp, new_uv_layers


def _weld_geometry(verts, polys, mat_idx, sharp, uv_layers, eps=1e-5):
    """Merge duplicate/near-duplicate vertices (grid hash).

    Exact duplicates always land in the same cell; the first vertex of a
    cluster is kept verbatim. Degenerate faces created by merging are
    dropped; material indices, sharp flags and per-loop UVs are carried
    over for the kept faces. Returns (verts, polys, mat_idx, sharp,
    uv_layers) - unchanged when nothing merges."""
    n = len(verts or [])
    if not verts or not polys or eps <= 0:
        return verts, polys, mat_idx, sharp, uv_layers
    cmap = {}
    remap = [0] * n
    new_verts = []
    for i, v in enumerate(verts):
        key = (round(float(v[0]) / eps), round(float(v[1]) / eps),
               round(float(v[2]) / eps))
        j = cmap.get(key)
        if j is None:
            j = len(new_verts)
            cmap[key] = j
            new_verts.append(tuple(v))
        remap[i] = j
    if len(new_verts) == n:
        return verts, polys, mat_idx, sharp, uv_layers
    offsets = [0]
    for _p in polys:
        offsets.append(offsets[-1] + len(_p))
    rebuild_uv = bool(uv_layers) and all(
        len(uv) == offsets[-1] for _nm, uv in uv_layers)
    new_uv = [[] for _ in uv_layers] if rebuild_uv else []
    new_polys = []
    kept = []
    seen = set()
    for fi, poly in enumerate(polys):
        base = offsets[fi]
        npoly = []
        nloops = []
        prev = None
        valid = True
        for k, vi in enumerate(poly):
            if not (0 <= vi < n):
                valid = False
                break
            c = remap[vi]
            if c != prev:
                npoly.append(c)
                nloops.append(base + k)
                prev = c
        if not valid or len(npoly) < 3:
            continue
        _mi_key = (mat_idx[fi] if mat_idx is not None and len(mat_idx) == len(polys) else None,
                   sharp[fi] if sharp is not None and len(sharp) == len(polys) else None)
        key = (tuple(npoly), _mi_key)
        if key in seen:
            continue
        seen.add(key)
        new_polys.append(npoly)
        kept.append(fi)
        if rebuild_uv:
            for li in nloops:
                for uvi, (_nm, uv) in enumerate(uv_layers):
                    new_uv[uvi].append(uv[li])
    if not new_polys:
        return verts, polys, mat_idx, sharp, uv_layers
    new_mat = ([mat_idx[i] for i in kept]
               if mat_idx is not None and len(mat_idx) == len(polys) else None)
    new_sharp = ([sharp[i] for i in kept]
                 if sharp is not None and len(sharp) == len(polys) else None)
    new_uv_layers = ([(nm, new_uv[i]) for i, (nm, _uv) in enumerate(uv_layers)]
                     if rebuild_uv else [])
    return new_verts, new_polys, new_mat, new_sharp, new_uv_layers


def _emit_compact_rows(ap, varname, row_texts, expr):
    """Compact scope: rows of numbers as zlib + Base64 text in a variable.

    row_texts: iterator with one line of text per element (numbers separated
    by spaces). Writes an assignment of the form:
        varname = [expr for _s in _zlib.decompress(_b64.b64decode(...))
                   .decode("ascii").split("|") if _s]
    (expr uses _s as the line of the element.)
    """
    import zlib as _zl
    import base64 as _b64m
    text = "|".join(row_texts)
    blob = _b64m.b64encode(
        _zl.compress(text.encode("ascii"), 9)).decode("ascii")
    ap(f"{varname} = [{expr} for _s in _zlib.decompress(_b64.b64decode(")
    for _i in range(0, len(blob), 100):
        ap(f'    "{blob[_i:_i + 100]}"')
    ap(')).decode("ascii").split("|") if _s]')


def vec_repr(seq, trim=None):
    vals = list(seq)[:trim] if trim else list(seq)
    return "(" + ", ".join(fnum(v) for v in vals) + ")"


def py_repr(v):
    if isinstance(v, str):
        return repr(v)
    if isinstance(v, bool):
        return repr(v)
    if isinstance(v, int):
        return repr(v)
    if isinstance(v, float):
        return fnum(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(py_repr(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(repr(k) + ": " + py_repr(val) for k, val in v.items()) + "}"
    if isinstance(v, bytes):
        return repr(cstr(v))
    return repr(str(v))


def prop_repr(v):
    """Literal for custom properties: 1.0 must stay a float there."""
    if isinstance(v, float) and math.isfinite(v):
        text = fnum(v)
        return text if any(c in text for c in ".e") else text + ".0"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(prop_repr(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k!r}: {prop_repr(x)}"
                               for k, x in v.items()) + "}"
    return py_repr(v)


def camel_to_bpy(stem):
    s = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", stem)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.upper()


# ----------------------------------------------------------------------
# Built-in pure Python zstd decoder (RFC 8478) as fallback, so that
# compressed .blend files can be read without installing anything.
# ----------------------------------------------------------------------

class _PzError(Exception):
    pass


class _PzFwdBits:
    """Vorwaerts-LSB-Bitreader."""
    __slots__ = ("d", "pos")

    def __init__(self, data):
        self.d = data + b"\x00" * 8
        self.pos = 0

    def read(self, n):
        if n == 0:
            return 0
        p = self.pos
        chunk = int.from_bytes(self.d[p >> 3:(p >> 3) + 8], "little")
        self.pos = p + n
        return (chunk >> (p & 7)) & ((1 << n) - 1)

    def peek(self, n):
        if n == 0:
            return 0
        p = self.pos
        chunk = int.from_bytes(self.d[p >> 3:(p >> 3) + 8], "little")
        return (chunk >> (p & 7)) & ((1 << n) - 1)

    def byte_pos(self):
        return (self.pos + 7) // 8


class _PzRevBits:
    """Bit reader that runs backwards (as in the FSE and Huffman streams).

    Values are written forwards with the lowest bit first, so n bits read
    backwards from "pos" are the little-endian number in [pos - n, pos).
    Bits before the start of the stream are zero."""
    __slots__ = ("d", "pos")

    def __init__(self, data):
        if not data or data[-1] == 0:
            raise _PzError("invalid bit stream (no end mark)")
        hb = data[-1].bit_length() - 1  # highest set bit = end mark
        self.d = data
        self.pos = (len(data) - 1) * 8 + hb  # next bit to read: pos-1

    def read(self, n):
        if n == 0:
            return 0
        lo = self.pos = self.pos - n
        if lo >= 0:
            b = lo >> 3
            return (int.from_bytes(self.d[b:b + 8], "little") >> (lo & 7)) & ((1 << n) - 1)
        if lo + n <= 0:
            return 0
        return (int.from_bytes(self.d[:8], "little") & ((1 << (lo + n)) - 1)) << -lo

    @property
    def overflow(self):
        return self.pos < 0


def _pz_fse_read_ncount(fwd, max_sym, max_acc_log):
    """Normalisierte Haeufigkeiten lesen (RFC 8478, Abschnitt 4.1.1)."""
    acc_log = fwd.read(4) + 5
    if acc_log > max_acc_log or acc_log > 24:
        raise _PzError("invalid accuracy log")
    table_size = 1 << acc_log
    counts = []
    allocated = 0
    while allocated < table_size:
        remaining = table_size - allocated + 1  # highest decoded value
        n_values = remaining + 1
        nb_bits = (n_values - 1).bit_length()
        threshold = (1 << nb_bits) - n_values
        if nb_bits == 0:
            decoded = 0
        else:
            r = fwd.peek(nb_bits)
            low = r & ((1 << (nb_bits - 1)) - 1)
            if low < threshold:
                fwd.read(nb_bits - 1)
                decoded = low
            else:
                fwd.read(nb_bits)
                decoded = r - threshold if r >= (1 << (nb_bits - 1)) else r
        prob = decoded - 1
        counts.append(prob)
        if len(counts) > max_sym + 1:
            raise _PzError("too many symbols in the FSE description")
        if prob == 0:
            while True:
                rep = fwd.read(2)
                counts.extend([0] * rep)
                if len(counts) > max_sym + 1:
                    raise _PzError("too many symbols in the FSE description")
                if rep < 3:
                    break
        else:
            allocated += prob if prob > 0 else 1
    return counts, acc_log


def _pz_fse_build_table(counts, acc_log):
    """Build the decoding table (symbol, num_bits, baseline) per state."""
    table_size = 1 << acc_log
    sym_table = [-1] * table_size
    high = table_size - 1
    for sym, c in enumerate(counts):
        if c == -1:
            sym_table[high] = sym
            high -= 1
    step = (table_size >> 1) + (table_size >> 3) + 3
    mask = table_size - 1
    position = 0
    for sym, c in enumerate(counts):
        if c <= 0:
            continue
        for _ in range(c):
            while sym_table[position] != -1:
                position = (position + step) & mask
            sym_table[position] = sym
            position = (position + step) & mask
    states_of = {}
    for idx, sym in enumerate(sym_table):
        if sym >= 0:
            states_of.setdefault(sym, []).append(idx)
    nb_bits = [0] * table_size
    baseline = [0] * table_size
    for sym, states in states_of.items():
        c = len(states)
        if counts[sym] == -1:
            nb_bits[states[0]] = acc_log
            baseline[states[0]] = 0
            continue
        p = c.bit_length() - 1
        if c == (1 << p):
            low_count = 0
            nb_high = acc_log - p
            nb_low = nb_high
        else:
            low_count = (1 << (p + 1)) - c
            nb_high = acc_log - p - 1
            nb_low = nb_high + 1
        base = 0
        for oi in list(range(low_count, c)) + list(range(low_count)):
            st = states[oi]
            if oi < low_count:
                nb_bits[st] = nb_low
                w = 1 << nb_low
            else:
                nb_bits[st] = nb_high
                w = 1 << nb_high
            baseline[st] = base
            base += w
    return sym_table, nb_bits, baseline


def _pz_fse_decode_two_state(rev, table, acc_log):
    """Two interleaved FSE states (for Huffman weights)."""
    sym_t, nb_t, base_t = table
    s1 = rev.read(acc_log)
    s2 = rev.read(acc_log)
    out = []
    while True:
        out.append(sym_t[s1])
        s1 = base_t[s1] + rev.read(nb_t[s1])
        if rev.overflow:
            out.append(sym_t[s2])
            s2 = base_t[s2] + rev.read(nb_t[s2])
            break
        out.append(sym_t[s2])
        s2 = base_t[s2] + rev.read(nb_t[s2])
        if rev.overflow:
            out.append(sym_t[s1])
            s1 = base_t[s1] + rev.read(nb_t[s1])
            break
        if len(out) > 300:
            raise _PzError("too many Huffman weights")
    return out


def _pz_huff_read_weights(data):
    """Huffman-Baum: Gewichte lesen + letztes Gewicht deduzieren."""
    if not data:
        raise _PzError("empty Huffman description")
    hb = data[0]
    if hb >= 128:
        n = hb - 127
        weights = []
        for i in range(n):
            byte = data[1 + i // 2]
            weights.append(byte >> 4 if i % 2 == 0 else byte & 0xF)
        consumed = 1 + (n + 1) // 2
    else:
        if hb == 0:
            raise _PzError("invalid Huffman description")
        fwd = _PzFwdBits(data[1:])
        counts, acc_log = _pz_fse_read_ncount(fwd, max_sym=63, max_acc_log=6)
        table = _pz_fse_build_table(counts, acc_log)
        start = 1 + fwd.byte_pos()
        rev = _PzRevBits(data[start:1 + hb])
        weights = _pz_fse_decode_two_state(rev, table, acc_log)
        consumed = 1 + hb
    # Derive the last weight ("next power of two")
    total = 0
    for w in weights:
        if w > 0:
            total += 1 << (w - 1)
    if total == 0:
        raise _PzError("all Huffman weights are zero")
    power = 1 << total.bit_length()  # smallest power of two > total
    last_contrib = power - total
    if last_contrib & (last_contrib - 1):
        raise _PzError("inconsistent Huffman weights")
    weights.append(last_contrib.bit_length())  # 2^(w-1) = last_contrib
    max_bits = power.bit_length() - 1
    return weights, max_bits, consumed


def _pz_huff_build(weights, max_bits):
    """Lookup tables: prefix -> symbol, prefix -> number of bits."""
    if max_bits > 11:
        raise _PzError("Huffman code too long")
    order = sorted((w, sym) for sym, w in enumerate(weights) if w > 0)
    syms = bytearray(1 << max_bits)
    lens = bytearray(1 << max_bits)
    code = 0
    prev_len = None
    for w, sym in order:
        length = max_bits + 1 - w
        if prev_len is not None:
            code += 1
            if length < prev_len:
                code >>= (prev_len - length)
        prev_len = length
        base = code << (max_bits - length)
        count = 1 << (max_bits - length)
        if base + count > len(syms):
            raise _PzError("inconsistent Huffman weights")
        syms[base:base + count] = bytes((sym,)) * count
        lens[base:base + count] = bytes((length,)) * count
    if 0 in lens:
        raise _PzError("inconsistent Huffman weights")
    return syms, lens


def _pz_huff_decode_stream(data, table, max_bits, n_symbols):
    rev = _PzRevBits(data)
    pos = rev.pos
    out = bytearray(n_symbols)
    syms, lens = table
    mask = (1 << max_bits) - 1
    word = struct.Struct("<Q").unpack_from
    i = 0
    # Four symbols from one 64-bit word: at most 4 * 11 bits plus 7 bits of
    # alignment, as long as 64 bits are left in front of the position.
    end = n_symbols - 3
    while i < end and pos >= 64:
        lo = pos - 56
        bits = word(data, lo >> 3)[0] >> (lo & 7)
        left = 56 - max_bits
        k = (bits >> left) & mask
        out[i] = syms[k]
        left -= lens[k]
        k = (bits >> left) & mask
        out[i + 1] = syms[k]
        left -= lens[k]
        k = (bits >> left) & mask
        out[i + 2] = syms[k]
        left -= lens[k]
        k = (bits >> left) & mask
        out[i + 3] = syms[k]
        pos = lo + left - lens[k] + max_bits
        i += 4
    rev.pos = pos
    while i < n_symbols:
        k = rev.read(max_bits)
        out[i] = syms[k]
        rev.pos += max_bits - lens[k]
        i += 1
    if rev.pos < 0:
        raise _PzError("the Huffman stream ends early")
    return bytes(out)


_PZ_LL_BASE = list(range(16)) + [16, 18, 20, 22, 24, 28, 32, 40, 48, 64,
                              128, 256, 512, 1024, 2048, 4096, 8192,
                              16384, 32768, 65536]
_PZ_LL_EXTRA = [0] * 16 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 6, 7, 8, 9, 10, 11, 12,
                        13, 14, 15, 16]
_PZ_ML_BASE = [c + 3 for c in range(32)] + [35, 37, 39, 41, 43, 47, 51, 59,
                                         67, 83, 99, 131, 259, 515, 1027,
                                         2051, 4099, 8195, 16387, 32771,
                                         65539]
_PZ_ML_EXTRA = [0] * 32 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5, 7, 8, 9, 10, 11,
                        12, 13, 14, 15, 16]
_PZ_LL_DEFAULT = [4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1,
               2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1,
               -1, -1, -1, -1]
_PZ_ML_DEFAULT = [1, 4, 3, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1,
               1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
               1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1,
               -1, -1, -1, -1, -1]
_PZ_OF_DEFAULT = [1, 1, 1, 1, 1, 1, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1,
               1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1]

# Cache of the FSE tables for the default distributions
_PZ_DEFAULT_TABLES = {}


def _pz_default_table(kind):
    if kind not in _PZ_DEFAULT_TABLES:
        if kind == "ll":
            _PZ_DEFAULT_TABLES[kind] = (_pz_fse_build_table(_PZ_LL_DEFAULT, 6), 6)
        elif kind == "ml":
            _PZ_DEFAULT_TABLES[kind] = (_pz_fse_build_table(_PZ_ML_DEFAULT, 6), 6)
        else:
            _PZ_DEFAULT_TABLES[kind] = (_pz_fse_build_table(_PZ_OF_DEFAULT, 5), 5)
    return _PZ_DEFAULT_TABLES[kind]


def _pz_read_fse_table(data, pos, kind, max_sym, max_acc, prev):
    """Read an FSE table, depending on the mode: (table, acc_log, new_pos,
    table_obj)."""
    mode = kind[1]
    if mode == 0:  # Predefined
        table, acc = _pz_default_table(kind[0])
        return table, acc, pos, ("fse", table, acc)
    if mode == 1:  # RLE
        return None, 0, pos + 1, ("rle", data[pos])
    if mode == 3:  # Repeat
        if prev is None:
            raise _PzError("repeat mode without an earlier table")
        if prev[0] == "rle":
            return None, 0, pos, prev
        return prev[1], prev[2], pos, prev
    # FSE_Compressed
    fwd = _PzFwdBits(data[pos:])
    counts, acc = _pz_fse_read_ncount(fwd, max_sym, max_acc)
    table = _pz_fse_build_table(counts, acc)
    return table, acc, pos + fwd.byte_pos(), ("fse", table, acc)


def _pz_decode_literals(block, prev_huff):
    """Gibt (literals, consumed_bytes, huff_state) zurueck."""
    b0 = block[0]
    lit_type = b0 & 3
    sf = (b0 >> 2) & 3
    if lit_type in (0, 1):
        if sf in (0, 2):
            regen = b0 >> 3
            hdr = 1
        elif sf == 1:
            regen = (b0 >> 4) + (block[1] << 4)
            hdr = 2
        else:
            regen = (b0 >> 4) + (block[1] << 4) + (block[2] << 12)
            hdr = 3
        if lit_type == 0:
            return bytes(block[hdr:hdr + regen]), hdr + regen, prev_huff
        return bytes([block[hdr]]) * regen, hdr + 1, prev_huff
    # Huffman compressed
    if sf == 0:
        bits = 10
        hdr = 3
        streams = 1
    elif sf == 1:
        bits = 10
        hdr = 3
        streams = 4
    elif sf == 2:
        bits = 14
        hdr = 4
        streams = 4
    else:
        bits = 18
        hdr = 5
        streams = 4
    word = int.from_bytes(block[:hdr], "little")
    mask = (1 << bits) - 1
    regen = (word >> 4) & mask
    comp = (word >> (4 + bits)) & mask
    content_end = hdr + comp
    if lit_type == 2:
        weights, max_bits, wconsumed = _pz_huff_read_weights(block[hdr:content_end])
        table = _pz_huff_build(weights, max_bits)
        huff_state = (table, max_bits)
        streams_data = block[hdr + wconsumed:content_end]
    else:
        if prev_huff is None:
            raise _PzError("literals without an earlier Huffman table")
        table, max_bits = prev_huff
        huff_state = prev_huff
        streams_data = block[hdr:content_end]
    if streams == 1:
        literals = _pz_huff_decode_stream(streams_data, table, max_bits, regen)
    else:
        s1 = struct.unpack_from("<H", streams_data, 0)[0]
        s2 = struct.unpack_from("<H", streams_data, 2)[0]
        s3 = struct.unpack_from("<H", streams_data, 4)[0]
        s4 = len(streams_data) - 6 - s1 - s2 - s3
        per = (regen + 3) // 4
        counts = [per, per, per, regen - 3 * per]
        chunks = []
        off = 6
        for size, cnt in ((s1, counts[0]), (s2, counts[1]),
                          (s3, counts[2]), (s4, counts[3])):
            chunks.append(_pz_huff_decode_stream(
                streams_data[off:off + size], table, max_bits, cnt))
            off += size
        literals = b"".join(chunks)
    return literals, content_end, huff_state


def _pz_decode_block(block, out, frame_start, rep, state):
    """state: dict with prev_huff, prev_ll, prev_of, prev_ml (per frame)."""
    literals, consumed, huff_state = _pz_decode_literals(block, state.get("huff"))
    state["huff"] = huff_state
    seq = block[consumed:]
    if not seq:
        out += literals
        return rep
    b0 = seq[0]
    if b0 == 0:
        out += literals
        return rep
    if b0 < 128:
        nb_seq = b0
        pos = 1
    elif b0 < 255:
        nb_seq = ((b0 - 128) << 8) + seq[1]
        pos = 2
    else:
        nb_seq = seq[1] + (seq[2] << 8) + 0x7F00
        pos = 3
    modes = seq[pos]
    pos += 1
    kinds = (("ll", (modes >> 6) & 3, 35, 9, state.get("ll")),
             ("of", (modes >> 4) & 3, 31, 8, state.get("of")),
             ("ml", (modes >> 2) & 3, 52, 9, state.get("ml")))
    tables = {}
    for kind_name, mode, max_sym, max_acc, prev in kinds:
        table, acc, pos2, tobj = _pz_read_fse_table(
            seq, pos, (kind_name, mode), max_sym, max_acc, prev)
        tables[kind_name] = (table, acc, tobj)
        state[kind_name] = tobj
        pos = pos2
    rev = _PzRevBits(seq[pos:])

    def init_state(name):
        table, acc, tobj = tables[name]
        if tobj[0] == "rle":
            return 0
        return rev.read(acc)

    st_ll = init_state("ll")
    st_of = init_state("of")
    st_ml = init_state("ml")
    lit_pos = 0
    rep = list(rep)
    for i in range(nb_seq):
        # Symbols of the current state
        t_ll, _, tobj_ll = tables["ll"]
        t_ml, _, tobj_ml = tables["ml"]
        t_of, _, tobj_of = tables["of"]
        ll_sym = tobj_ll[1] if tobj_ll[0] == "rle" else t_ll[0][st_ll]
        ml_sym = tobj_ml[1] if tobj_ml[0] == "rle" else t_ml[0][st_ml]
        of_sym = tobj_of[1] if tobj_of[0] == "rle" else t_of[0][st_of]
        # Extra-Bits in Reihenfolge Offset, Match, Literal
        of_val = (1 << of_sym) + rev.read(of_sym)
        ml_len = _PZ_ML_BASE[ml_sym] + rev.read(_PZ_ML_EXTRA[ml_sym])
        ll_len = _PZ_LL_BASE[ll_sym] + rev.read(_PZ_LL_EXTRA[ll_sym])
        # Execute
        out += literals[lit_pos:lit_pos + ll_len]
        lit_pos += ll_len
        if of_val > 3:
            offset = of_val - 3
        elif ll_len == 0:
            if of_val == 1:
                offset = rep[1]
            elif of_val == 2:
                offset = rep[2]
            else:
                offset = rep[0] - 1
        else:
            offset = rep[of_val - 1]
        if offset <= 0:
            raise _PzError("invalid offset 0")
        start = len(out) - offset
        if start < frame_start:
            raise _PzError("offset before the start of the frame")
        if offset >= ml_len:
            out += out[start:start + ml_len]
        else:
            pat = bytes(out[start:])
            q, r = divmod(ml_len, offset)
            out += pat * q + pat[:r]
        # Repeat history after RFC 8878, 3.1.1.5: the update depends on the
        # offset CODE, not on the resolved value. Codes that are no repeats
        # (of_val > 3, or of_val == 3 with ll == 0) push the history; repeat
        # codes move the chosen element to the front.
        if of_val > 3 or (of_val == 3 and ll_len == 0):
            rep[2] = rep[1]
            rep[1] = rep[0]
            rep[0] = offset
        elif ll_len == 0:
            if of_val == 1:      # RO2 chosen -> swap RO1/RO2
                rep[1] = rep[0]
                rep[0] = offset
            else:                # of_val == 2: RO3 chosen -> rotate
                rep[2] = rep[1]
                rep[1] = rep[0]
                rep[0] = offset
        else:
            if of_val == 2:      # RO2 chosen -> swap
                rep[1] = rep[0]
                rep[0] = offset
            elif of_val == 3:    # RO3 chosen -> rotate
                rep[2] = rep[1]
                rep[1] = rep[0]
                rep[0] = offset
            # of_val == 1: RO1 chosen -> unchanged
            # Update the states (LL, ML, OF), not needed after the last
            # sequence
        if i < nb_seq - 1:
            if tobj_ll[0] == "fse":
                st_ll = t_ll[2][st_ll] + rev.read(t_ll[1][st_ll])
            if tobj_ml[0] == "fse":
                st_ml = t_ml[2][st_ml] + rev.read(t_ml[1][st_ml])
            if tobj_of[0] == "fse":
                st_of = t_of[2][st_of] + rev.read(t_of[1][st_of])
    out += literals[lit_pos:]
    return rep


def _zstd_frames(data):
    """Walk all zstd frames without decoding them.

    Returns [(checksum flag, [(type, position, size)], size limit)]. Raises
    _PzError if the data ends early, which the fast decoders below do not
    always report. "size limit" is an upper bound of the decoded size."""
    frames = []
    pos, n = 0, len(data)

    def need(count):
        if pos + count > n:
            raise _PzError("the file is incomplete")
    while pos < n:
        need(4)
        magic = struct.unpack_from("<I", data, pos)[0]
        if 0x184D2A50 <= magic <= 0x184D2A5F:  # skippable frame
            need(8)
            size = struct.unpack_from("<I", data, pos + 4)[0]
            need(8 + size)
            pos += 8 + size
            continue
        if magic != 0xFD2FB528:
            raise _PzError("not a zstd frame")
        need(6)
        fh = data[pos + 4]
        pos += 5
        single_seg = (fh >> 5) & 1
        did_size = (0, 1, 2, 4)[fh & 3]
        fcs_size = (single_seg, 2, 4, 8)[fh >> 6]
        pos += 0 if single_seg else 1  # window descriptor
        need(did_size + fcs_size)
        if any(data[pos:pos + did_size]):
            raise _PzError("zstd dictionaries are not supported")
        pos += did_size
        content = int.from_bytes(data[pos:pos + fcs_size], "little")
        if fcs_size == 2:
            content += 256
        pos += fcs_size
        blocks = []
        last = 0
        while not last:
            need(3)
            bh = int.from_bytes(data[pos:pos + 3], "little")
            pos += 3
            last, btype, bsize = bh & 1, (bh >> 1) & 3, bh >> 3
            if btype == 3:
                raise _PzError("reserved block type")
            stored = 1 if btype == 1 else bsize
            need(stored)
            blocks.append((btype, pos, bsize))
            pos += stored
        checksum = (fh >> 2) & 1
        if checksum:
            need(4)
            pos += 4
        frames.append((checksum, blocks,
                       content if fcs_size else len(blocks) * 131072))
    return frames


def _pzstd_decompress(data):
    """Decode complete zstd frames (without dictionary support)."""
    out = bytearray()
    for _checksum, blocks, _limit in _zstd_frames(data):
        frame_start = len(out)
        rep = [1, 4, 8]
        state = {}
        for btype, pos, bsize in blocks:
            if btype == 0:
                out += data[pos:pos + bsize]
            elif btype == 1:
                out += data[pos:pos + 1] * bsize
            else:
                rep = _pz_decode_block(data[pos:pos + bsize], out,
                                       frame_start, rep, state)
    return bytes(out)


def _zstd_decompress_any(data):
    """Decompress zstd data with the first decoder that works."""
    # 1) Python >= 3.14: Stdlib compression.zstd
    try:
        from compression import zstd as _czstd
        return _czstd.decompress(data)
    except Exception:
        pass
    # 2) pip package 'zstandard' (if installed: fastest)
    try:
        import zstandard as _zsmod
        rdr = _zsmod.ZstdDecompressor().stream_reader(io.BytesIO(data))
        return rdr.read()
    except Exception:
        pass
    # 3) external zstd program
    try:
        import shutil as _shutil
        import subprocess as _subprocess
        exe = (_shutil.which("zstd") or _shutil.which("unzstd")
               or _shutil.which("pzstd"))
        if exe:
            p = _subprocess.run([exe, "-d", "-c", "-q"], input=data,
                                stdout=_subprocess.PIPE,
                                stderr=_subprocess.DEVNULL, timeout=600)
            if p.returncode == 0 and p.stdout:
                return p.stdout
    except Exception:
        pass
    # 4) system library libzstd through ctypes (single frame only)
    try:
        import ctypes
        import ctypes.util
        libname = ctypes.util.find_library("zstd")
        if libname:
            lib = ctypes.CDLL(libname)
            lib.ZSTD_getFrameContentSize.restype = ctypes.c_ulonglong
            lib.ZSTD_decompress.restype = ctypes.c_size_t
            lib.ZSTD_isError.restype = ctypes.c_uint
            lib.ZSTD_findFrameCompressedSize.restype = ctypes.c_size_t
            frame_size = lib.ZSTD_findFrameCompressedSize(
                ctypes.c_char_p(data), len(data))
            if frame_size == len(data):
                size = lib.ZSTD_getFrameContentSize(
                    ctypes.c_char_p(data), len(data))
                if 0 < size < (1 << 31):
                    dst = ctypes.create_string_buffer(size)
                    got = lib.ZSTD_decompress(
                        dst, size, ctypes.c_char_p(data), len(data))
                    if not lib.ZSTD_isError(got) and got == size:
                        return dst.raw
    except Exception:
        pass
    # 5) built-in pure Python decoder (slow, but always available)
    return _pzstd_decompress(data)


def _magic_hint(data):
    """Recognize the file format by its first bytes (for error messages)."""
    if data[:4] == b"\x28\xb5\x2f\xfd":
        return "zstd"
    if data[:3] == b"\x1f\x8b\x08":
        return "gzip"
    if data[:6] == b"\xfd7zXZ\x00":
        return "xz/LZMA"
    if data[:4] == b"PK\x03\x04":
        return "ZIP"
    if data[:7] == b"BLENDER" and len(data) > 9 and 48 <= data[7] <= 57:
        return "BLENDER (format since Blender 5.0)"
    if data[:7] == b"BLENDER":
        return "BLENDER header with invalid architecture or byte order"
    return "unknown"


_DECOMPRESS_CACHE = {}


def decompress_blend(data):
    """Decompress a .blend payload, with a small in-process cache.

    The web UI uploads the same file for analysis and again for
    conversion; compressed files (zstd) only get decoded once."""
    _probe = data[3:] if data[:3] == b"\xef\xbb\xbf" else data
    if _probe[:7] == b"BLENDER":
        return _probe
    try:
        import hashlib as _hl
        _key = (_hl.blake2b(data, digest_size=16).digest(), len(data))
    except Exception:
        return _decompress_blend_uncached(data)
    _hit = _DECOMPRESS_CACHE.get(_key)
    if _hit is not None:
        return _hit
    _out = _decompress_blend_uncached(data)
    if len(_DECOMPRESS_CACHE) >= 4:
        _DECOMPRESS_CACHE.clear()
    _DECOMPRESS_CACHE[_key] = _out
    return _out


# Refuse files that unpack to more than this (default 8 GB)
_MAX_UNPACKED = max(1, _env_int("BLEND2CODE_MAX_UNPACKED_MB", 8192)) * 1024 * 1024


def _check_unpacked(size):
    if size > _MAX_UNPACKED:
        raise BlendExportError(
            f"The file unpacks to more than {_MAX_UNPACKED // (1024 * 1024)} "
            "MB. Raise BLEND2CODE_MAX_UNPACKED_MB if that is intended.")


def _decompress_blend_uncached(data):
    if data[:3] == b"\xef\xbb\xbf":  # accept a UTF-8 BOM before the header
        data = data[3:]
    if data[:7] == b"BLENDER":
        return data
    if data[:3] == b"\x1f\x8b\x08":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as fh:
                out = bytearray()
                while chunk := fh.read(1 << 24):
                    out += chunk
                    _check_unpacked(len(out))
        except BlendExportError:
            raise
        except Exception as e:
            raise BlendExportError(f"The gzip data could not be decompressed: {e}")
        return bytes(out)
    if data[:4] == b"\x28\xb5\x2f\xfd":  # zstd (since Blender 3.0)
        try:
            _check_unpacked(sum(f[2] for f in _zstd_frames(data)))
            return _zstd_decompress_any(data)
        except BlendExportError:
            raise
        except Exception as e:
            raise BlendExportError(
                f"The zstd data could not be decompressed: {e}. If the file "
                "opens in Blender, save it there without compression "
                "(File > Save As > Compress off).")
    _is_xz = data[:6] == b"\xfd7zXZ\x00"
    _is_lzma = _is_xz or (len(data) > 13 and data[0] <= 224
                          and 4096 <= int.from_bytes(data[1:5], "little") < 2 ** 31)
    if _is_lzma:
        # xz/LZMA: not written by Blender, but accepted
        try:
            import lzma
            out = lzma.decompress(data)
            if out[:7] == b"BLENDER":
                return out
        except Exception as e:
            if _is_xz:
                raise BlendExportError(
                    f"The LZMA data could not be decompressed: {e}")
    raise BlendExportError(
        "This is not a .blend file (no BLENDER header). "
        f"Detected format: {_magic_hint(data)}; first bytes: {data[:16]!r}. "
        "Please use the original file as saved by Blender.")


# ----------------------------------------------------------------------
# Enums / mappings (checked with Blender 4.5)
# ----------------------------------------------------------------------

OBJ_TYPE_MAP = {
    0: "EMPTY", 1: "MESH", 2: "CURVE", 3: "SURFACE", 4: "FONT", 5: "META",
    10: "LIGHT", 11: "CAMERA", 12: "SPEAKER", 22: "LATTICE", 25: "ARMATURE",
    13: "LIGHT_PROBE", 27: "CURVES", 28: "POINTCLOUD", 29: "VOLUME",
}
FMODIFIER_TYPE_MAP = {1: "GENERATOR", 2: "FNGENERATOR", 3: "ENVELOPE",
                      4: "CYCLES", 5: "NOISE", 8: "LIMITS", 9: "STEPPED"}
PROBE_TYPE_MAP = {0: "SPHERE", 1: "PLANE", 2: "VOLUME"}
TEXTURE_TYPE_MAP = {0: "NONE", 1: "CLOUDS", 2: "WOOD", 3: "MARBLE", 4: "MAGIC",
                    5: "BLEND", 6: "STUCCI", 7: "NOISE", 8: "IMAGE",
                    11: "MUSGRAVE", 12: "VORONOI", 13: "DISTORTED_NOISE"}
DATA_CLASS_TO_BPY = {
    "Mesh": "MESH", "Curve": "CURVE", "bArmature": "ARMATURE",
    "Armature": "ARMATURE", "Lattice": "LATTICE", "MetaBall": "META",
    "PointCloud": "POINTCLOUD", "Volume": "VOLUME", "Speaker": "SPEAKER",
    "Lamp": "LIGHT", "Camera": "CAMERA", "bGPdata": "GPENCIL",
    "GreasePencil": "GPENCIL", "LightProbe": "LIGHT_PROBE", "Curves": "CURVES",
}
LAMP_TYPE_MAP = {0: "POINT", 1: "SUN", 2: "SPOT", 4: "AREA"}
CAMERA_TYPE_MAP = {0: "PERSP", 1: "ORTHO", 2: "PANO"}
DRIVER_TYPE_MAP = {0: "AVERAGE", 1: "SCRIPTED", 2: "SUM", 3: "MIN", 4: "MAX"}
DRIVER_VAR_TYPE_MAP = {0: "SINGLE_PROP", 1: "ROTATION_DIFF", 2: "LOC_DIFF",
                       3: "TRANSFORMS", 4: "CONTEXT_PROP"}
DRIVER_CHANNEL_MAP = ("LOC_X", "LOC_Y", "LOC_Z", "ROT_X", "ROT_Y", "ROT_Z",
                      "SCALE_X", "SCALE_Y", "SCALE_Z", "SCALE_AVG", "ROT_W")
DRIVER_ROTATION_MAP = ("AUTO", "XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX",
                       "QUATERNION", "SWING_TWIST_X", "SWING_TWIST_Y",
                       "SWING_TWIST_Z")
INTERP_MAP = {0: "CONSTANT", 1: "LINEAR", 2: "BEZIER", 3: "BACK", 4: "BOUNCE",
              5: "CIRC", 6: "CUBIC", 7: "ELASTIC", 8: "EXPO", 9: "QUAD",
              10: "QUART", 11: "QUINT", 12: "SINE"}
EASING_MAP = {0: "AUTO", 1: "EASE_IN", 2: "EASE_OUT", 3: "EASE_IN_OUT"}
HANDLE_MAP = {0: "FREE", 1: "AUTO", 2: "VECTOR", 3: "ALIGNED",
              4: "AUTO_CLAMPED", 5: "ALIGNED"}
SPLINE_TYPE_MAP = {0: "POLY", 1: "BEZIER", 2: "BSPLINE", 3: "CARDINAL", 4: "NURBS"}

MODIFIER_EXCEPTIONS = {
    "SubsurfModifierData": "SUBSURF",
    "MultiResModifierData": "MULTIRES",
    "SoftBodyModifierData": "SOFT_BODY",
    "SoftbodyModifierData": "SOFT_BODY",
    "LaplacianDeformModifierData": "LAPLACIANDEFORM",
}

# Modifier types that newer Blender versions no longer have (creating them
# would fail there, so only a comment is written)
MODIFIER_SKIP_TYPES = {"SMOKE", "FLUIDSIM", "NURBS_PATH"}

RB_SHAPE_MAP = {0: "BOX", 1: "SPHERE", 2: "CAPSULE", 3: "CYLINDER", 4: "CONE",
                5: "CONVEX_HULL", 6: "MESH", 7: "COMPOUND"}
PARTICLE_RENDER_MAP = {0: "NONE", 1: "HALO", 5: "LINE", 6: "PATH",
                       7: "OBJECT", 8: "COLLECTION"}
SOFT_COLLISION_MAP = {0: "MANUAL", 1: "AVERAGE", 2: "MINIMAL",
                      3: "MAXIMAL", 4: "MINMAX"}

CONSTRAINT_TYPE_MAP = {
    "bLocLimitConstraint": "LIMIT_LOCATION",
    "bRotLimitConstraint": "LIMIT_ROTATION",
    "bSizeLimitConstraint": "LIMIT_SCALE",
    "bScaleLimitConstraint": "LIMIT_SCALE",
    "bLocateLikeConstraint": "COPY_LOCATION",
    "bCopyLocConstraint": "COPY_LOCATION",
    "bRotateLikeConstraint": "COPY_ROTATION",
    "bCopyRotConstraint": "COPY_ROTATION",
    "bSizeLikeConstraint": "COPY_SCALE",
    "bCopyScaleConstraint": "COPY_SCALE",
    "bTransLikeConstraint": "COPY_TRANSFORMS",
    "bCopyTransformsConstraint": "COPY_TRANSFORMS",
    "bTransformConstraint": "TRANSFORM",
    "bTransformationConstraint": "TRANSFORM",
    "bDistLimitConstraint": "LIMIT_DISTANCE",
    "bLimitDistanceConstraint": "LIMIT_DISTANCE",
    "bTrackConstraint": "TRACK_TO",
    "bTrackToConstraint": "TRACK_TO",
    "bDampedTrackConstraint": "DAMPED_TRACK",
    "bDampTrackConstraint": "DAMPED_TRACK",
    "bKinematicConstraint": "IK",
    "bArmatureConstraint": "ARMATURE",
    "bChildOfConstraint": "CHILD_OF",
    "bFloorConstraint": "FLOOR",
    "bMinMaxConstraint": "FLOOR",
    "bFollowPathConstraint": "FOLLOW_PATH",
    "bClampToConstraint": "CLAMP_TO",
    "bSameVolumeConstraint": "MAINTAIN_VOLUME",
    "bMaintainVolumeConstraint": "MAINTAIN_VOLUME",
    "bShrinkwrapConstraint": "SHRINKWRAP",
    "bActionConstraint": "ACTION",
    "bSTTransformConstraint": "STRETCH_TO",
    "bStretchToConstraint": "STRETCH_TO",
    "bLockTrackConstraint": "LOCKED_TRACK",
}

# ----------------------------------------------------------------------
# Stored field (DNA) <-> Python property (RNA)
#
# Entry: (python_attribute, stored_path, kind, argument, default)
#   stored_path  "a.b", "a.0" (array item), "r+g+b" (joined), "x|y" (first
#                one that exists)
#   kind         v value, S scaled, O offset, s string, r data-block,
#                b flag bit (mask, inverted), B flag bits as a bool array,
#                e enum (mask, {stored: identifier}), E enum set
#   default      left out of the generated script when equal; None = always
#                written
# "<GROUP>/*" holds entries shared by the group; specific ones win.
# ----------------------------------------------------------------------

# BEGIN GENERATED FIELD MAPS
# Measured with tools/generate_field_maps.py on Blender 5.0.1, 4.5.18 LTS, 4.2.23 LTS. Do not edit by hand.
DNA_CLASS_TYPES = {
    'ArmatureModifierData': 'MOD/ARMATURE',
    'ArrayModifierData': 'MOD/ARRAY',
    'BevelModifierData': 'MOD/BEVEL',
    'BooleanModifierData': 'MOD/BOOLEAN',
    'BuildModifierData': 'MOD/BUILD',
    'CastModifierData': 'MOD/CAST',
    'ClothModifierData': 'MOD/CLOTH',
    'CorrectiveSmoothModifierData': 'MOD/CORRECTIVE_SMOOTH',
    'CurveModifierData': 'MOD/CURVE',
    'DataTransferModifierData': 'MOD/DATA_TRANSFER',
    'DecimateModifierData': 'MOD/DECIMATE',
    'DisplaceModifierData': 'MOD/DISPLACE',
    'EdgeSplitModifierData': 'MOD/EDGE_SPLIT',
    'ExplodeModifierData': 'MOD/EXPLODE',
    'GreasePencilArmatureModifierData': 'MOD/GREASE_PENCIL_ARMATURE',
    'GreasePencilArrayModifierData': 'MOD/GREASE_PENCIL_ARRAY',
    'GreasePencilBuildModifierData': 'MOD/GREASE_PENCIL_BUILD',
    'GreasePencilColorModifierData': 'MOD/GREASE_PENCIL_COLOR',
    'GreasePencilDashModifierData': 'MOD/GREASE_PENCIL_DASH',
    'GreasePencilEnvelopeModifierData': 'MOD/GREASE_PENCIL_ENVELOPE',
    'GreasePencilHookModifierData': 'MOD/GREASE_PENCIL_HOOK',
    'GreasePencilLatticeModifierData': 'MOD/GREASE_PENCIL_LATTICE',
    'GreasePencilLengthModifierData': 'MOD/GREASE_PENCIL_LENGTH',
    'GreasePencilMirrorModifierData': 'MOD/GREASE_PENCIL_MIRROR',
    'GreasePencilMultiModifierData': 'MOD/GREASE_PENCIL_MULTIPLY',
    'GreasePencilNoiseModifierData': 'MOD/GREASE_PENCIL_NOISE',
    'GreasePencilOffsetModifierData': 'MOD/GREASE_PENCIL_OFFSET',
    'GreasePencilOpacityModifierData': 'MOD/GREASE_PENCIL_OPACITY',
    'GreasePencilOutlineModifierData': 'MOD/GREASE_PENCIL_OUTLINE',
    'GreasePencilShrinkwrapModifierData': 'MOD/GREASE_PENCIL_SHRINKWRAP',
    'GreasePencilSimplifyModifierData': 'MOD/GREASE_PENCIL_SIMPLIFY',
    'GreasePencilSmoothModifierData': 'MOD/GREASE_PENCIL_SMOOTH',
    'GreasePencilSubdivModifierData': 'MOD/GREASE_PENCIL_SUBDIV',
    'GreasePencilTextureModifierData': 'MOD/GREASE_PENCIL_TEXTURE',
    'GreasePencilThickModifierData': 'MOD/GREASE_PENCIL_THICKNESS',
    'GreasePencilTimeModifierData': 'MOD/GREASE_PENCIL_TIME',
    'GreasePencilTintModifierData': 'MOD/GREASE_PENCIL_TINT',
    'GreasePencilWeightAngleModifierData': 'MOD/GREASE_PENCIL_VERTEX_WEIGHT_ANGLE',
    'GreasePencilWeightProximityModifierData': 'MOD/GREASE_PENCIL_VERTEX_WEIGHT_PROXIMITY',
    'HookModifierData': 'MOD/HOOK',
    'LaplacianDeformModifierData': 'MOD/LAPLACIANDEFORM',
    'LaplacianSmoothModifierData': 'MOD/LAPLACIANSMOOTH',
    'LatticeModifierData': 'MOD/LATTICE',
    'MaskModifierData': 'MOD/MASK',
    'MeshCacheModifierData': 'MOD/MESH_CACHE',
    'MeshDeformModifierData': 'MOD/MESH_DEFORM',
    'MeshSeqCacheModifierData': 'MOD/MESH_SEQUENCE_CACHE',
    'MeshToVolumeModifierData': 'MOD/MESH_TO_VOLUME',
    'MirrorModifierData': 'MOD/MIRROR',
    'MultiresModifierData': 'MOD/MULTIRES',
    'NormalEditModifierData': 'MOD/NORMAL_EDIT',
    'OceanModifierData': 'MOD/OCEAN',
    'ParticleInstanceModifierData': 'MOD/PARTICLE_INSTANCE',
    'RemeshModifierData': 'MOD/REMESH',
    'ScrewModifierData': 'MOD/SCREW',
    'ShrinkwrapModifierData': 'MOD/SHRINKWRAP',
    'SimpleDeformModifierData': 'MOD/SIMPLE_DEFORM',
    'SkinModifierData': 'MOD/SKIN',
    'SmoothModifierData': 'MOD/SMOOTH',
    'SolidifyModifierData': 'MOD/SOLIDIFY',
    'SubsurfModifierData': 'MOD/SUBSURF',
    'SurfaceDeformModifierData': 'MOD/SURFACE_DEFORM',
    'TriangulateModifierData': 'MOD/TRIANGULATE',
    'UVProjectModifierData': 'MOD/UV_PROJECT',
    'UVWarpModifierData': 'MOD/UV_WARP',
    'VolumeDisplaceModifierData': 'MOD/VOLUME_DISPLACE',
    'VolumeToMeshModifierData': 'MOD/VOLUME_TO_MESH',
    'WarpModifierData': 'MOD/WARP',
    'WaveModifierData': 'MOD/WAVE',
    'WeightVGEditModifierData': 'MOD/VERTEX_WEIGHT_EDIT',
    'WeightVGMixModifierData': 'MOD/VERTEX_WEIGHT_MIX',
    'WeightVGProximityModifierData': 'MOD/VERTEX_WEIGHT_PROXIMITY',
    'WeightedNormalModifierData': 'MOD/WEIGHTED_NORMAL',
    'WeldModifierData': 'MOD/WELD',
    'WireframeModifierData': 'MOD/WIREFRAME',
    'bActionConstraint': 'CON/ACTION',
    'bArmatureConstraint': 'CON/ARMATURE',
    'bCameraSolverConstraint': 'CON/CAMERA_SOLVER',
    'bChildOfConstraint': 'CON/CHILD_OF',
    'bClampToConstraint': 'CON/CLAMP_TO',
    'bDampTrackConstraint': 'CON/DAMPED_TRACK',
    'bDistLimitConstraint': 'CON/LIMIT_DISTANCE',
    'bFollowPathConstraint': 'CON/FOLLOW_PATH',
    'bFollowTrackConstraint': 'CON/FOLLOW_TRACK',
    'bGeometryAttributeConstraint': 'CON/GEOMETRY_ATTRIBUTE',
    'bKinematicConstraint': 'CON/IK',
    'bLocLimitConstraint': 'CON/LIMIT_LOCATION',
    'bLocateLikeConstraint': 'CON/COPY_LOCATION',
    'bLockTrackConstraint': 'CON/LOCKED_TRACK',
    'bMinMaxConstraint': 'CON/FLOOR',
    'bObjectSolverConstraint': 'CON/OBJECT_SOLVER',
    'bPivotConstraint': 'CON/PIVOT',
    'bRotLimitConstraint': 'CON/LIMIT_ROTATION',
    'bRotateLikeConstraint': 'CON/COPY_ROTATION',
    'bSameVolumeConstraint': 'CON/MAINTAIN_VOLUME',
    'bShrinkwrapConstraint': 'CON/SHRINKWRAP',
    'bSizeLikeConstraint': 'CON/COPY_SCALE',
    'bSizeLimitConstraint': 'CON/LIMIT_SCALE',
    'bSplineIKConstraint': 'CON/SPLINE_IK',
    'bStretchToConstraint': 'CON/STRETCH_TO',
    'bTrackToConstraint': 'CON/TRACK_TO',
    'bTransLikeConstraint': 'CON/COPY_TRANSFORMS',
    'bTransformCacheConstraint': 'CON/TRANSFORM_CACHE',
    'bTransformConstraint': 'CON/TRANSFORM',
}
KNOWN_NODE_TYPES = set("""
CompositorNodeAlphaOver CompositorNodeAntiAliasing CompositorNodeBilateralblur
CompositorNodeBlur CompositorNodeBokehBlur CompositorNodeBokehImage
CompositorNodeBoxMask CompositorNodeBrightContrast CompositorNodeChannelMatte
CompositorNodeChromaMatte CompositorNodeColorBalance
CompositorNodeColorCorrection CompositorNodeColorMatte
CompositorNodeColorSpill CompositorNodeCombHSVA CompositorNodeCombRGBA
CompositorNodeCombYCCA CompositorNodeCombYUVA CompositorNodeCombineColor
CompositorNodeCombineXYZ CompositorNodeComposite
CompositorNodeConvertColorSpace CompositorNodeConvertToDisplay
CompositorNodeConvolve CompositorNodeCornerPin CompositorNodeCrop
CompositorNodeCryptomatte CompositorNodeCryptomatteV2 CompositorNodeCurveRGB
CompositorNodeCurveVec CompositorNodeDBlur CompositorNodeDefocus
CompositorNodeDenoise CompositorNodeDespeckle CompositorNodeDiffMatte
CompositorNodeDilateErode CompositorNodeDisplace CompositorNodeDistanceMatte
CompositorNodeDoubleEdgeMask CompositorNodeEllipseMask CompositorNodeExposure
CompositorNodeFilter CompositorNodeFlip CompositorNodeGamma
CompositorNodeGlare CompositorNodeGroup CompositorNodeHueCorrect
CompositorNodeHueSat CompositorNodeIDMask CompositorNodeImage
CompositorNodeImageCoordinates CompositorNodeImageInfo CompositorNodeInpaint
CompositorNodeInvert CompositorNodeKeying CompositorNodeKeyingScreen
CompositorNodeKuwahara CompositorNodeLensdist CompositorNodeLevels
CompositorNodeLumaMatte CompositorNodeMapRange CompositorNodeMapUV
CompositorNodeMapValue CompositorNodeMask CompositorNodeMath
CompositorNodeMixRGB CompositorNodeMovieClip CompositorNodeMovieDistortion
CompositorNodeNormal CompositorNodeNormalize CompositorNodeOutputFile
CompositorNodePixelate CompositorNodePlaneTrackDeform CompositorNodePosterize
CompositorNodePremulKey CompositorNodeRGB CompositorNodeRGBToBW
CompositorNodeRLayers CompositorNodeRelativeToPixel CompositorNodeRotate
CompositorNodeScale CompositorNodeSceneTime CompositorNodeSepHSVA
CompositorNodeSepRGBA CompositorNodeSepYCCA CompositorNodeSepYUVA
CompositorNodeSeparateColor CompositorNodeSeparateXYZ CompositorNodeSetAlpha
CompositorNodeSplit CompositorNodeStabilize CompositorNodeSunBeams
CompositorNodeSwitch CompositorNodeSwitchView CompositorNodeTexture
CompositorNodeTime CompositorNodeTonemap CompositorNodeTrackPos
CompositorNodeTransform CompositorNodeTranslate CompositorNodeValToRGB
CompositorNodeValue CompositorNodeVecBlur CompositorNodeViewer
CompositorNodeZcombine FunctionNodeAlignEulerToVector
FunctionNodeAlignRotationToVector FunctionNodeAxesToRotation
FunctionNodeAxisAngleToRotation FunctionNodeBitMath FunctionNodeBooleanMath
FunctionNodeCombineColor FunctionNodeCombineMatrix
FunctionNodeCombineTransform FunctionNodeCompare FunctionNodeEulerToRotation
FunctionNodeFindInString FunctionNodeFloatToInt FunctionNodeFormatString
FunctionNodeHashValue FunctionNodeInputBool FunctionNodeInputColor
FunctionNodeInputInt FunctionNodeInputRotation
FunctionNodeInputSpecialCharacters FunctionNodeInputString
FunctionNodeInputVector FunctionNodeIntegerMath FunctionNodeInvertMatrix
FunctionNodeInvertRotation FunctionNodeMatchString
FunctionNodeMatrixDeterminant FunctionNodeMatrixMultiply
FunctionNodeProjectPoint FunctionNodeQuaternionToRotation
FunctionNodeRandomValue FunctionNodeReplaceString FunctionNodeRotateEuler
FunctionNodeRotateRotation FunctionNodeRotateVector
FunctionNodeRotationToAxisAngle FunctionNodeRotationToEuler
FunctionNodeRotationToQuaternion FunctionNodeSeparateColor
FunctionNodeSeparateMatrix FunctionNodeSeparateTransform
FunctionNodeSliceString FunctionNodeStringLength FunctionNodeStringToValue
FunctionNodeTransformDirection FunctionNodeTransformPoint
FunctionNodeTransposeMatrix FunctionNodeValueToString
GeometryNodeAccumulateField GeometryNodeAttributeDomainSize
GeometryNodeAttributeStatistic GeometryNodeBake GeometryNodeBlurAttribute
GeometryNodeBoundBox GeometryNodeCameraInfo GeometryNodeCaptureAttribute
GeometryNodeClosureInput GeometryNodeClosureOutput GeometryNodeCollectionInfo
GeometryNodeCombineBundle GeometryNodeConvexHull GeometryNodeCornersOfEdge
GeometryNodeCornersOfFace GeometryNodeCornersOfVertex GeometryNodeCurveArc
GeometryNodeCurveEndpointSelection GeometryNodeCurveHandleTypeSelection
GeometryNodeCurveLength GeometryNodeCurveOfPoint
GeometryNodeCurvePrimitiveBezierSegment GeometryNodeCurvePrimitiveCircle
GeometryNodeCurvePrimitiveLine GeometryNodeCurvePrimitiveQuadrilateral
GeometryNodeCurveQuadraticBezier GeometryNodeCurveSetHandles
GeometryNodeCurveSpiral GeometryNodeCurveSplineType GeometryNodeCurveStar
GeometryNodeCurveToMesh GeometryNodeCurveToPoints
GeometryNodeCurvesToGreasePencil GeometryNodeDeformCurvesOnSurface
GeometryNodeDeleteGeometry GeometryNodeDistributePointsInGrid
GeometryNodeDistributePointsInVolume GeometryNodeDistributePointsOnFaces
GeometryNodeDualMesh GeometryNodeDuplicateElements
GeometryNodeEdgePathsToCurves GeometryNodeEdgePathsToSelection
GeometryNodeEdgesOfCorner GeometryNodeEdgesOfVertex
GeometryNodeEdgesToFaceGroups GeometryNodeEvaluateClosure
GeometryNodeExtrudeMesh GeometryNodeFaceOfCorner GeometryNodeFieldAtIndex
GeometryNodeFieldAverage GeometryNodeFieldMinAndMax GeometryNodeFieldOnDomain
GeometryNodeFieldToGrid GeometryNodeFieldVariance GeometryNodeFillCurve
GeometryNodeFilletCurve GeometryNodeFlipFaces
GeometryNodeForeachGeometryElementInput
GeometryNodeForeachGeometryElementOutput GeometryNodeGeometryToInstance
GeometryNodeGetNamedGrid GeometryNodeGizmoDial GeometryNodeGizmoLinear
GeometryNodeGizmoTransform GeometryNodeGreasePencilToCurves
GeometryNodeGridAdvect GeometryNodeGridCurl GeometryNodeGridDivergence
GeometryNodeGridGradient GeometryNodeGridInfo GeometryNodeGridLaplacian
GeometryNodeGridPrune GeometryNodeGridToMesh GeometryNodeGridVoxelize
GeometryNodeGroup GeometryNodeImageInfo GeometryNodeImageTexture
GeometryNodeImportCSV GeometryNodeImportOBJ GeometryNodeImportPLY
GeometryNodeImportSTL GeometryNodeImportText GeometryNodeImportVDB
GeometryNodeIndexOfNearest GeometryNodeIndexSwitch
GeometryNodeInputActiveCamera GeometryNodeInputCollection
GeometryNodeInputCurveHandlePositions GeometryNodeInputCurveTilt
GeometryNodeInputEdgeSmooth GeometryNodeInputID GeometryNodeInputImage
GeometryNodeInputIndex GeometryNodeInputInstanceBounds
GeometryNodeInputInstanceRotation GeometryNodeInputInstanceScale
GeometryNodeInputMaterial GeometryNodeInputMaterialIndex
GeometryNodeInputMeshEdgeAngle GeometryNodeInputMeshEdgeNeighbors
GeometryNodeInputMeshEdgeVertices GeometryNodeInputMeshFaceArea
GeometryNodeInputMeshFaceIsPlanar GeometryNodeInputMeshFaceNeighbors
GeometryNodeInputMeshIsland GeometryNodeInputMeshVertexNeighbors
GeometryNodeInputNamedAttribute GeometryNodeInputNamedLayerSelection
GeometryNodeInputNormal GeometryNodeInputObject GeometryNodeInputPosition
GeometryNodeInputRadius GeometryNodeInputSceneTime
GeometryNodeInputShadeSmooth GeometryNodeInputShortestEdgePaths
GeometryNodeInputSplineCyclic GeometryNodeInputSplineResolution
GeometryNodeInputTangent GeometryNodeInputVoxelIndex
GeometryNodeInstanceOnPoints GeometryNodeInstanceTransform
GeometryNodeInstancesToPoints GeometryNodeInterpolateCurves
GeometryNodeIsViewport GeometryNodeJoinGeometry GeometryNodeList
GeometryNodeListGetItem GeometryNodeListLength GeometryNodeMaterialSelection
GeometryNodeMenuSwitch GeometryNodeMergeByDistance GeometryNodeMergeLayers
GeometryNodeMeshBoolean GeometryNodeMeshCircle GeometryNodeMeshCone
GeometryNodeMeshCube GeometryNodeMeshCylinder
GeometryNodeMeshFaceSetBoundaries GeometryNodeMeshGrid
GeometryNodeMeshIcoSphere GeometryNodeMeshLine GeometryNodeMeshToCurve
GeometryNodeMeshToDensityGrid GeometryNodeMeshToPoints
GeometryNodeMeshToSDFGrid GeometryNodeMeshToVolume GeometryNodeMeshUVSphere
GeometryNodeObjectInfo GeometryNodeOffsetCornerInFace
GeometryNodeOffsetPointInCurve GeometryNodePoints GeometryNodePointsOfCurve
GeometryNodePointsToCurves GeometryNodePointsToSDFGrid
GeometryNodePointsToVertices GeometryNodePointsToVolume GeometryNodeProximity
GeometryNodeRaycast GeometryNodeRealizeInstances GeometryNodeRemoveAttribute
GeometryNodeRepeatInput GeometryNodeRepeatOutput GeometryNodeReplaceMaterial
GeometryNodeResampleCurve GeometryNodeReverseCurve GeometryNodeRotateInstances
GeometryNodeSDFGridBoolean GeometryNodeSDFGridFillet
GeometryNodeSDFGridLaplacian GeometryNodeSDFGridMean
GeometryNodeSDFGridMeanCurvature GeometryNodeSDFGridMedian
GeometryNodeSDFGridOffset GeometryNodeSampleCurve GeometryNodeSampleGrid
GeometryNodeSampleGridIndex GeometryNodeSampleIndex GeometryNodeSampleNearest
GeometryNodeSampleNearestSurface GeometryNodeSampleUVSurface
GeometryNodeScaleElements GeometryNodeScaleInstances GeometryNodeSelfObject
GeometryNodeSeparateBundle GeometryNodeSeparateComponents
GeometryNodeSeparateGeometry GeometryNodeSetCurveHandlePositions
GeometryNodeSetCurveNormal GeometryNodeSetCurveRadius GeometryNodeSetCurveTilt
GeometryNodeSetGeometryName GeometryNodeSetGreasePencilColor
GeometryNodeSetGreasePencilDepth GeometryNodeSetGreasePencilSoftness
GeometryNodeSetGridBackground GeometryNodeSetGridTransform GeometryNodeSetID
GeometryNodeSetInstanceTransform GeometryNodeSetMaterial
GeometryNodeSetMaterialIndex GeometryNodeSetMeshNormal
GeometryNodeSetPointRadius GeometryNodeSetPosition GeometryNodeSetShadeSmooth
GeometryNodeSetSplineCyclic GeometryNodeSetSplineResolution
GeometryNodeSimulationInput GeometryNodeSimulationOutput
GeometryNodeSortElements GeometryNodeSplineLength GeometryNodeSplineParameter
GeometryNodeSplitEdges GeometryNodeSplitToInstances
GeometryNodeStoreNamedAttribute GeometryNodeStoreNamedGrid
GeometryNodeStringJoin GeometryNodeStringToCurves GeometryNodeSubdivideCurve
GeometryNodeSubdivideMesh GeometryNodeSubdivisionSurface GeometryNodeSwitch
GeometryNodeTool3DCursor GeometryNodeToolActiveElement GeometryNodeToolFaceSet
GeometryNodeToolMousePosition GeometryNodeToolSelection
GeometryNodeToolSetFaceSet GeometryNodeToolSetSelection GeometryNodeTransform
GeometryNodeTranslateInstances GeometryNodeTriangulate GeometryNodeTrimCurve
GeometryNodeUVPackIslands GeometryNodeUVTangent GeometryNodeUVUnwrap
GeometryNodeVertexOfCorner GeometryNodeViewer GeometryNodeViewportTransform
GeometryNodeVolumeCube GeometryNodeVolumeToMesh GeometryNodeWarning
ShaderNodeAddShader ShaderNodeAmbientOcclusion ShaderNodeAttribute
ShaderNodeBackground ShaderNodeBevel ShaderNodeBlackbody
ShaderNodeBrightContrast ShaderNodeBsdfAnisotropic ShaderNodeBsdfDiffuse
ShaderNodeBsdfGlass ShaderNodeBsdfHair ShaderNodeBsdfHairPrincipled
ShaderNodeBsdfMetallic ShaderNodeBsdfPrincipled ShaderNodeBsdfRayPortal
ShaderNodeBsdfRefraction ShaderNodeBsdfSheen ShaderNodeBsdfToon
ShaderNodeBsdfTranslucent ShaderNodeBsdfTransparent ShaderNodeBump
ShaderNodeCameraData ShaderNodeClamp ShaderNodeCombineColor
ShaderNodeCombineHSV ShaderNodeCombineRGB ShaderNodeCombineXYZ
ShaderNodeDisplacement ShaderNodeEeveeSpecular ShaderNodeEmission
ShaderNodeFloatCurve ShaderNodeFresnel ShaderNodeGamma ShaderNodeGroup
ShaderNodeHairInfo ShaderNodeHoldout ShaderNodeHueSaturation ShaderNodeInvert
ShaderNodeLayerWeight ShaderNodeLightFalloff ShaderNodeLightPath
ShaderNodeMapRange ShaderNodeMapping ShaderNodeMath ShaderNodeMix
ShaderNodeMixRGB ShaderNodeMixShader ShaderNodeNewGeometry ShaderNodeNormal
ShaderNodeNormalMap ShaderNodeObjectInfo ShaderNodeOutputAOV
ShaderNodeOutputLight ShaderNodeOutputLineStyle ShaderNodeOutputMaterial
ShaderNodeOutputWorld ShaderNodeParticleInfo ShaderNodePointInfo ShaderNodeRGB
ShaderNodeRGBCurve ShaderNodeRGBToBW ShaderNodeRadialTiling ShaderNodeScript
ShaderNodeSeparateColor ShaderNodeSeparateHSV ShaderNodeSeparateRGB
ShaderNodeSeparateXYZ ShaderNodeShaderToRGB ShaderNodeSqueeze
ShaderNodeSubsurfaceScattering ShaderNodeTangent ShaderNodeTexBrick
ShaderNodeTexChecker ShaderNodeTexCoord ShaderNodeTexEnvironment
ShaderNodeTexGabor ShaderNodeTexGradient ShaderNodeTexIES ShaderNodeTexImage
ShaderNodeTexMagic ShaderNodeTexNoise ShaderNodeTexPointDensity
ShaderNodeTexSky ShaderNodeTexVoronoi ShaderNodeTexWave
ShaderNodeTexWhiteNoise ShaderNodeUVAlongStroke ShaderNodeUVMap
ShaderNodeValToRGB ShaderNodeValue ShaderNodeVectorCurve
ShaderNodeVectorDisplacement ShaderNodeVectorMath ShaderNodeVectorRotate
ShaderNodeVectorTransform ShaderNodeVertexColor ShaderNodeVolumeAbsorption
ShaderNodeVolumeCoefficients ShaderNodeVolumeInfo ShaderNodeVolumePrincipled
ShaderNodeVolumeScatter ShaderNodeWavelength ShaderNodeWireframe
""".split())
# Menu inputs of nodes: {node: {input: {stored: entry}}}
MENU_INPUTS = {
    'CompositorNodeAlphaOver': {
        'Type': {0: 'Over', 1: 'Disjoint Over', 2: 'Conjoint Over'},
    },
    'CompositorNodeBlur': {
        'Type': {0: 'Flat', 1: 'Tent', 2: 'Quadratic', 3: 'Cubic', 5: 'Gaussian', 7: 'Fast Gaussian', 4: 'Catrom', 6: 'Mitch'},
    },
    'CompositorNodeBoxMask': {
        'Operation': {0: 'Add', 1: 'Subtract', 2: 'Multiply', 3: 'Not'},
    },
    'CompositorNodeChannelMatte': {
        'Color Space': {0: 'RGB', 1: 'HSV', 2: 'YUV', 3: 'YCbCr'},
        'RGB Key Channel': {0: 'R', 1: 'G', 2: 'B'},
        'HSV Key Channel': {0: 'H', 1: 'S', 2: 'V'},
        'YUV Key Channel': {0: 'Y', 1: 'U', 2: 'V'},
        'YCbCr Key Channel': {0: 'Y', 1: 'Cb', 2: 'Cr'},
        'Limit Method': {0: 'Single', 1: 'Max'},
        'RGB Limit Channel': {0: 'R', 1: 'G', 2: 'B'},
        'HSV Limit Channel': {0: 'H', 1: 'S', 2: 'V'},
        'YUV Limit Channel': {0: 'Y', 1: 'U', 2: 'V'},
        'YCbCr Limit Channel': {0: 'Y', 1: 'Cb', 2: 'Cr'},
    },
    'CompositorNodeColorBalance': {
        'Type': {0: 'Lift/Gamma/Gain', 1: 'Offset/Power/Slope (ASC-CDL)', 2: 'White Point'},
    },
    'CompositorNodeColorSpill': {
        'Spill Channel': {0: 'R', 1: 'G', 2: 'B'},
        'Limit Method': {0: 'Single', 1: 'Average'},
        'Limit Channel': {0: 'R', 1: 'G', 2: 'B'},
    },
    'CompositorNodeConvolve': {
        'Kernel Data Type': {0: 'Float', 1: 'Color'},
    },
    'CompositorNodeCornerPin': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeDenoise': {
        'Prefilter': {1: 'None', 0: 'Fast', 2: 'Accurate'},
        'Quality': {0: 'Follow Scene', 1: 'High', 2: 'Balanced', 3: 'Fast'},
    },
    'CompositorNodeDilateErode': {
        'Type': {0: 'Steps', 1: 'Threshold', 2: 'Distance', 3: 'Feather'},
        'Falloff': {0: 'Smooth', 1: 'Sphere', 2: 'Root', 7: 'Inverse Square', 3: 'Sharp', 4: 'Linear'},
    },
    'CompositorNodeDisplace': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeDistanceMatte': {
        'Color Space': {0: 'RGB', 1: 'YCC'},
    },
    'CompositorNodeEllipseMask': {
        'Operation': {0: 'Add', 1: 'Subtract', 2: 'Multiply', 3: 'Not'},
    },
    'CompositorNodeFilter': {
        'Type': {0: 'Soften', 1: 'Box Sharpen', 7: 'Diamond Sharpen', 2: 'Laplace', 3: 'Sobel', 4: 'Prewitt', 5: 'Kirsch', 6: 'Shadow'},
    },
    'CompositorNodeGlare': {
        'Type': {4: 'Bloom', 3: 'Ghosts', 2: 'Streaks', 1: 'Fog Glow', 0: 'Simple Star', 5: 'Sun Beams', 6: 'Kernel'},
        'Quality': {0: 'High', 1: 'Medium', 2: 'Low'},
        'Kernel Data Type': {0: 'Float', 1: 'Color'},
    },
    'CompositorNodeKeying': {
        'Feather Falloff': {0: 'Smooth', 1: 'Sphere', 2: 'Root', 7: 'Inverse Square', 3: 'Sharp', 4: 'Linear'},
    },
    'CompositorNodeKuwahara': {
        'Type': {0: 'Classic', 1: 'Anisotropic'},
    },
    'CompositorNodeLensdist': {
        'Type': {0: 'Radial', 1: 'Horizontal'},
    },
    'CompositorNodeLevels': {
        'Channel': {1: 'Combined', 2: 'Red', 3: 'Green', 4: 'Blue', 5: 'Luminance'},
    },
    'CompositorNodeMapUV': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeMask': {
        'Size Source': {0: 'Scene Size', 256: 'Fixed', 512: 'Fixed/Scene'},
    },
    'CompositorNodeMovieDistortion': {
        'Type': {0: 'Undistort', 1: 'Distort'},
    },
    'CompositorNodePremulKey': {
        'Type': {0: 'To Premultiplied', 1: 'To Straight'},
    },
    'CompositorNodeRotate': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeScale': {
        'Type': {0: 'Relative', 1: 'Absolute', 2: 'Scene Size', 3: 'Render Size'},
        'Frame Type': {0: 'Stretch', 1: 'Fit', 2: 'Crop'},
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeSetAlpha': {
        'Type': {0: 'Apply Mask', 1: 'Replace Alpha'},
    },
    'CompositorNodeStabilize': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeTonemap': {
        'Type': {1: 'R/D Photoreceptor', 0: 'Rh Simple'},
    },
    'CompositorNodeTrackPos': {
        'Mode': {0: 'Absolute', 1: 'Relative Start', 2: 'Relative Frame', 3: 'Absolute Frame'},
    },
    'CompositorNodeTransform': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'CompositorNodeTranslate': {
        'Interpolation': {0: 'Nearest', 1: 'Bilinear', 2: 'Bicubic', 3: 'Anisotropic'},
        'Extension X': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
        'Extension Y': {0: 'Clip', 1: 'Extend', 2: 'Repeat'},
    },
    'FunctionNodeMatchString': {
        'Operation': {0: 'Starts With', 1: 'Ends With', 2: 'Contains'},
    },
    'GeometryNodeDistributePointsInVolume': {
        'Mode': {0: 'Random', 1: 'Grid'},
    },
    'GeometryNodeFillCurve': {
        'Mode': {0: 'Triangles', 1: 'N-gons'},
    },
    'GeometryNodeFilletCurve': {
        'Mode': {0: 'Bézier', 1: 'Poly'},
    },
    'GeometryNodeGridAdvect': {
        'Integration Scheme': {0: 'Semi-Lagrangian', 1: 'Midpoint', 2: 'Runge-Kutta 3', 3: 'Runge-Kutta 4', 4: 'MacCormack', 5: 'BFECC'},
        'Limiter': {0: 'None', 1: 'Clamp', 2: 'Revert'},
    },
    'GeometryNodeGridPrune': {
        'Mode': {0: 'Inactive', 1: 'Threshold', 2: 'SDF'},
    },
    'GeometryNodeMergeByDistance': {
        'Mode': {0: 'All', 1: 'Connected'},
    },
    'GeometryNodeMeshToVolume': {
        'Resolution Mode': {0: 'Amount', 1: 'Size'},
    },
    'GeometryNodePointsToVolume': {
        'Resolution Mode': {0: 'Amount', 1: 'Size'},
    },
    'GeometryNodeRaycast': {
        'Interpolation': {0: 'Interpolated', 1: 'Nearest'},
    },
    'GeometryNodeRemoveAttribute': {
        'Pattern Mode': {0: 'Exact', 1: 'Wildcard'},
    },
    'GeometryNodeResampleCurve': {
        'Mode': {2: 'Evaluated', 0: 'Count', 1: 'Length'},
    },
    'GeometryNodeSampleGrid': {
        'Interpolation': {0: 'Nearest Neighbor', 1: 'Trilinear', 2: 'Triquadratic'},
    },
    'GeometryNodeScaleElements': {
        'Scale Mode': {0: 'Uniform', 1: 'Single Axis'},
    },
    'GeometryNodeSetCurveNormal': {
        'Mode': {0: 'Minimum Twist', 1: 'Z Up', 2: 'Free'},
    },
    'GeometryNodeSubdivisionSurface': {
        'UV Smooth': {0: 'None', 1: 'Keep Corners', 2: 'Keep Corners, Junction', 3: 'Keep Corners, Junction', 4: 'Keep Boundaries', 5: 'All'},
        'Boundary Smooth': {1: 'Keep Corners', 0: 'All'},
    },
    'GeometryNodeTransform': {
        'Mode': {0: 'Components', 1: 'Matrix'},
    },
    'GeometryNodeTriangulate': {
        'Quad Method': {0: 'Beauty', 1: 'Fixed', 2: 'Fixed Alternate', 3: 'Shortest Diagonal', 4: 'Longest Diagonal'},
        'N-gon Method': {0: 'Beauty', 1: 'Clip'},
    },
    'GeometryNodeUVPackIslands': {
        'Method': {0: 'Bounding Box', 1: 'Convex Hull', 2: 'Exact Shape'},
    },
    'GeometryNodeUVTangent': {
        'Method': {0: 'Exact', 1: 'Fast'},
    },
    'GeometryNodeUVUnwrap': {
        'Method': {0: 'Angle Based', 1: 'Conformal'},
    },
    'GeometryNodeVolumeToMesh': {
        'Resolution Mode': {0: 'Grid', 1: 'Amount', 2: 'Size'},
    },
}
FIELD_MAPS = {
    'ARMATURE': (
        ('pose_position', 'flag', 'e', (1, {0: 'POSE', 1: 'REST'}), 'POSE'),
        ('display_type', 'drawtype', 'e', (0, {0: 'OCTAHEDRAL', 1: 'STICK', 2: 'BBONE', 3: 'ENVELOPE', 4: 'WIRE'}), 'OCTAHEDRAL'),
        ('show_axes', 'flag', 'b', (4, False), False),
        ('axes_position', 'axes_position', 'v', None, 0.0),
        ('relation_line_position', 'flag', 'e', (32, {0: 'TAIL', 32: 'HEAD'}), 'TAIL'),
        ('show_names', 'flag', 'b', (8, False), False),
        ('show_bone_custom_shapes', 'flag', 'b', (1024, True), True),
        ('show_bone_colors', 'flag', 'b', (2048, False), True),
        ('use_mirror_x', 'flag', 'b', (256, False), False),
    ),
    'BONE': (
        ('display_type', 'drawtype', 'e', (0, {-1: 'ARMATURE_DEFINED', 0: 'OCTAHEDRAL', 1: 'STICK', 2: 'BBONE', 3: 'ENVELOPE', 4: 'WIRE'}), 'ARMATURE_DEFINED'),
        ('use_inherit_rotation', 'flag', 'b', (512, True), True),
        ('use_envelope_multiply', 'flag', 'b', (2048, False), False),
        ('use_deform', 'flag', 'b', (4096, True), True),
        ('inherit_scale', 'inherit_scale_mode', 'e', (0, {0: 'FULL', 1: 'FIX_SHEAR', 2: 'AVERAGE', 3: 'NONE', 4: 'NONE_LEGACY', 5: 'ALIGNED'}), 'FULL'),
        ('use_local_location', 'flag', 'b', (4194304, True), True),
        ('use_relative_parent', 'flag', 'b', (8388608, False), False),
        ('show_wire', 'flag', 'b', (131072, False), False),
        ('use_cyclic_offset', 'flag', 'b', (262144, True), True),
        ('hide_select', 'flag', 'b', (2097152, False), False),
        ('envelope_distance', 'dist', 'v', None, 0.25),
        ('envelope_weight', 'weight', 'v', None, 1.0),
        ('head_radius', 'rad_head', 'v', None, 0.1),
        ('tail_radius', 'rad_tail', 'v', None, 0.05),
        ('bbone_segments', 'segments', 'v', None, 1),
        ('bbone_mapping_mode', 'bbone_mapping_mode', 'e', (0, {0: 'STRAIGHT', 1: 'CURVED'}), 'STRAIGHT'),
        ('bbone_x', 'xwidth', 'v', None, 0.1),
        ('bbone_z', 'zwidth', 'v', None, 0.1),
        ('bbone_handle_type_start', 'bbone_prev_type', 'e', (0, {0: 'AUTO', 1: 'ABSOLUTE', 2: 'RELATIVE', 3: 'TANGENT'}), 'AUTO'),
        ('bbone_handle_use_scale_start', 'bbone_prev_flag', 'B', ((1, 2, 4), False), (False, False, False)),
        ('bbone_handle_use_ease_start', 'bbone_prev_flag', 'b', (8, False), False),
        ('bbone_handle_type_end', 'bbone_next_type', 'e', (0, {0: 'AUTO', 1: 'ABSOLUTE', 2: 'RELATIVE', 3: 'TANGENT'}), 'AUTO'),
        ('bbone_handle_use_scale_end', 'bbone_next_flag', 'B', ((1, 2, 4), False), (False, False, False)),
        ('bbone_handle_use_ease_end', 'bbone_next_flag', 'b', (8, False), False),
        ('bbone_rollin', 'roll1', 'v', None, 0.0),
        ('bbone_rollout', 'roll2', 'v', None, 0.0),
        ('use_endroll_as_inroll', 'bbone_flag', 'b', (1, False), False),
        ('bbone_curveinx', 'curveInX', 'v', None, 0.0),
        ('bbone_curveinz', 'curveInY', 'v', None, 0.0),
        ('bbone_curveoutx', 'curveOutX', 'v', None, 0.0),
        ('bbone_curveoutz', 'curveOutY', 'v', None, 0.0),
        ('bbone_easein', 'ease1', 'v', None, 1.0),
        ('bbone_easeout', 'ease2', 'v', None, 1.0),
        ('use_scale_easing', 'bbone_flag', 'b', (2, False), False),
        ('bbone_scalein', 'scale_in', 'v', None, (1.0, 1.0, 1.0)),
        ('bbone_scaleout', 'scale_out', 'v', None, (1.0, 1.0, 1.0)),
        ('color.palette', 'color.palette_index', 'e', (0, {-1: 'CUSTOM', 0: 'DEFAULT', 1: 'THEME01', 2: 'THEME02', 3: 'THEME03', 4: 'THEME04', 5: 'THEME05', 6: 'THEME06', 7: 'THEME07', 8: 'THEME08', 9: 'THEME09', 10: 'THEME10', 11: 'THEME11', 12: 'THEME12', 13: 'THEME13', 14: 'THEME14', 15: 'THEME15', 16: 'THEME16', 17: 'THEME17', 18: 'THEME18', 19: 'THEME19', 20: 'THEME20'}), 'DEFAULT'),
    ),
    'CAMERA': (
        ('sensor_fit', 'sensor_fit', 'e', (0, {0: 'AUTO', 1: 'HORIZONTAL', 2: 'VERTICAL'}), 'AUTO'),
        ('passepartout_alpha', 'passepartalpha', 'v', None, 0.5),
        ('clip_start', 'clipsta', 'v', None, 0.1),
        ('clip_end', 'clipend', 'v', None, 1000.0),
        ('lens', 'lens', 'v', None, 50.0),
        ('sensor_width', 'sensor_x', 'v', None, 36.0),
        ('sensor_height', 'sensor_y', 'v', None, 24.0),
        ('ortho_scale', 'ortho_scale', 'v', None, 6.0),
        ('display_size', 'drawsize', 'v', None, 1.0),
        ('shift_x', 'shiftx', 'v', None, 0.0),
        ('shift_y', 'shifty', 'v', None, 0.0),
        ('show_limits', 'flag', 'b', (1, False), False),
        ('show_mist', 'flag', 'b', (2, False), False),
        ('show_passepartout', 'flag', 'b', (4, False), True),
        ('show_safe_areas', 'flag', 'b', (8, False), False),
        ('show_safe_center', 'flag', 'b', (512, False), False),
        ('show_name', 'flag', 'b', (16, False), False),
        ('show_sensor', 'flag', 'b', (256, False), False),
        ('show_background_images', 'flag', 'b', (1024, False), False),
        ('composition_guide_color', 'composition_guide_color', 'v', None, (0.5, 0.5, 0.5, 1.0)),
        ('show_composition_center', 'dtx', 'b', (1, False), False),
        ('show_composition_center_diagonal', 'dtx', 'b', (2, False), False),
        ('show_composition_thirds', 'dtx', 'b', (4, False), False),
        ('show_composition_golden', 'dtx', 'b', (8, False), False),
        ('show_composition_golden_tria_a', 'dtx', 'b', (16, False), False),
        ('show_composition_golden_tria_b', 'dtx', 'b', (32, False), False),
        ('show_composition_harmony_tri_a', 'dtx', 'b', (64, False), False),
        ('show_composition_harmony_tri_b', 'dtx', 'b', (128, False), False),
        ('panorama_type', 'panorama_type', 'e', (0, {0: 'EQUIRECTANGULAR', 1: 'FISHEYE_EQUIDISTANT', 2: 'FISHEYE_EQUISOLID', 3: 'MIRRORBALL', 4: 'FISHEYE_LENS_POLYNOMIAL', 5: 'EQUIANGULAR_CUBEMAP_FACE', 6: 'CENTRAL_CYLINDRICAL'}), 'FISHEYE_EQUISOLID'),
        ('fisheye_fov', 'fisheye_fov', 'v', None, 3.141593),
        ('fisheye_lens', 'fisheye_lens', 'v', None, 10.5),
        ('latitude_min', 'latitude_min', 'v', None, -1.570796),
        ('latitude_max', 'latitude_max', 'v', None, 1.570796),
        ('longitude_min', 'longitude_min', 'v', None, -3.141593),
        ('longitude_max', 'longitude_max', 'v', None, 3.141593),
        ('fisheye_polynomial_k0', 'fisheye_polynomial_k0', 'v', None, -1.173514e-05),
        ('fisheye_polynomial_k1', 'fisheye_polynomial_k1', 'v', None, -0.01998874),
        ('fisheye_polynomial_k2', 'fisheye_polynomial_k2', 'v', None, -3.352532e-06),
        ('fisheye_polynomial_k3', 'fisheye_polynomial_k3', 'v', None, 3.099275e-06),
        ('fisheye_polynomial_k4', 'fisheye_polynomial_k4', 'v', None, -2.606465e-08),
        ('central_cylindrical_range_u_min', 'central_cylindrical_range_u_min', 'v', None, -3.141593),
        ('central_cylindrical_range_u_max', 'central_cylindrical_range_u_max', 'v', None, 3.141593),
        ('central_cylindrical_range_v_min', 'central_cylindrical_range_v_min', 'v', None, -1.0),
        ('central_cylindrical_range_v_max', 'central_cylindrical_range_v_max', 'v', None, 1.0),
        ('central_cylindrical_radius', 'central_cylindrical_radius', 'v', None, 1.0),
        ('custom_shader', 'custom_shader', 'r', None, None),
        ('custom_mode', 'custom_mode', 'e', (0, {0: 'INTERNAL', 1: 'EXTERNAL'}), 'INTERNAL'),
        ('custom_bytecode', 'custom_bytecode', 's', None, ''),
        ('custom_bytecode_hash', 'custom_bytecode_hash', 's', None, ''),
        ('dof.use_dof', 'dof.flag', 'b', (1, False), False),
        ('dof.focus_object', 'dof.focus_object', 'r', None, None),
        ('dof.focus_subtarget', 'dof.focus_subtarget', 's', None, ''),
        ('dof.focus_distance', 'dof.focus_distance', 'v', None, 10.0),
        ('dof.aperture_fstop', 'dof.aperture_fstop', 'v', None, 2.8),
        ('dof.aperture_blades', 'dof.aperture_blades', 'v', None, 0),
        ('dof.aperture_rotation', 'dof.aperture_rotation', 'v', None, 0.0),
        ('dof.aperture_ratio', 'dof.aperture_ratio', 'v', None, 1.0),
        ('lens_unit', 'flag', 'e', (32, {0: 'MILLIMETERS', 32: 'FOV'}), 'MILLIMETERS'),
    ),
    'COLLECTION': (
        ('instance_offset', 'dupli_ofs', 'v', None, (0.0, 0.0, 0.0)),
        ('hide_select', 'flag', 'b', (2, False), False),
        ('hide_viewport', 'flag', 'b', (1, False), False),
        ('hide_render', 'flag', 'b', (8, False), False),
        ('lineart_usage', 'lineart_usage', 'e', (0, {0: 'INCLUDE', 1: 'OCCLUSION_ONLY', 2: 'EXCLUDE', 4: 'INTERSECTION_ONLY', 8: 'NO_INTERSECTION', 16: 'FORCE_INTERSECTION'}), 'INCLUDE'),
        ('lineart_use_intersection_mask', 'lineart_flags', 'b', (1, False), False),
        ('lineart_intersection_mask', 'lineart_intersection_mask', 'B', ((1, 2, 4, 8, 16, 32, 64, 128), False), (False, False, False, False, False, False, False, False)),
        ('lineart_intersection_priority', 'lineart_intersection_priority', 'v', None, 0),
        ('use_lineart_intersection_priority', 'lineart_flags', 'b', (2, False), False),
        ('color_tag', 'color_tag', 'e', (0, {-1: 'NONE', 0: 'COLOR_01', 1: 'COLOR_02', 2: 'COLOR_03', 3: 'COLOR_04', 4: 'COLOR_05', 5: 'COLOR_06', 6: 'COLOR_07', 7: 'COLOR_08'}), 'NONE'),
    ),
    'COLLISION': (
        ('damping_factor', 'pd.pdef_damp', 'v', None, 0.0),
        ('damping_random', 'pd.pdef_rdamp', 'v', None, 0.0),
        ('friction_factor', 'pd.pdef_frict', 'v', None, 0.0),
        ('friction_random', 'pd.pdef_rfrict', 'v', None, 0.0),
        ('permeability', 'pd.pdef_perm', 'v', None, 0.0),
        ('use_particle_kill', 'pd.flag', 'b', (16, False), False),
        ('stickiness', 'pd.pdef_stickness', 'v', None, 0.0),
        ('thickness_inner', 'pd.pdef_sbift', 'v', None, 0.2),
        ('thickness_outer', 'pd.pdef_sboft', 'v', None, 0.02),
        ('damping', 'pd.pdef_sbdamp', 'v', None, 0.1),
        ('absorption', 'pd.absorption', 'v', None, 0.0),
        ('cloth_friction', 'pd.pdef_cfrict', 'v', None, 5.0),
        ('use_culling', 'pd.flag', 'b', (524288, False), True),
        ('use_normal', 'pd.flag', 'b', (1048576, False), False),
        ('use', 'pd.deflect', 'v', None, 1),
    ),
    'CON/*': (
        ('owner_space', 'ownspace', 'e', (0, {0: 'WORLD', 1: 'LOCAL', 2: 'POSE', 3: 'LOCAL_WITH_PARENT', 4: 'LOCAL_OWNER_ORIENT', 5: 'CUSTOM'}), 'WORLD'),
        ('target_space', 'tarspace', 'e', (0, {0: 'WORLD', 1: 'LOCAL', 2: 'POSE', 3: 'LOCAL_WITH_PARENT', 4: 'LOCAL_OWNER_ORIENT', 5: 'CUSTOM'}), 'WORLD'),
        ('space_object', 'space_object', 'r', None, None),
        ('space_subtarget', 'space_subtarget', 's', None, ''),
        ('mute', 'flag', 'b', (512, False), False),
        ('influence', 'enforce', 'v', None, 1.0),
    ),
    'CON/ACTION': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('mix_mode', 'data.mix_mode', 'e', (0, {0: 'AFTER_FULL', 1: 'AFTER', 2: 'BEFORE', 3: 'BEFORE_FULL', 4: 'AFTER_SPLIT', 5: 'BEFORE_SPLIT', 6: 'REPLACE'}), 'AFTER'),
        ('transform_channel', 'data.type', 'e', (0, {0: 'ROTATION_X', 1: 'ROTATION_Y', 2: 'ROTATION_Z', 10: 'SCALE_X', 11: 'SCALE_Y', 12: 'SCALE_Z', 20: 'LOCATION_X', 21: 'LOCATION_Y', 22: 'LOCATION_Z'}), 'LOCATION_X'),
        ('last_slot_identifier', 'data.action_slot_name', 's', None, ''),
        ('use_bone_object_action', 'data.flag', 'b', (1, False), False),
        ('frame_start', 'data.start', 'v', None, 0),
        ('frame_end', 'data.end', 'v', None, 0),
        ('max', 'data.max', 'v', None, 0.0),
        ('min', 'data.min', 'v', None, 0.0),
        ('eval_time', 'data.eval_time', 'v', None, 0.0),
        ('use_eval_time', 'data.flag', 'b', (2, False), False),
        ('action', 'data.act', 'r', None, None),
    ),
    'CON/ARMATURE': (
        ('use_deform_preserve_volume', 'data.flag', 'b', (1, False), False),
        ('use_bone_envelopes', 'data.flag', 'b', (2, False), False),
        ('use_current_location', 'data.flag', 'b', (4, False), False),
    ),
    'CON/CAMERA_SOLVER': (
        ('use_active_clip', 'data.flag', 'b', (1, False), None),
    ),
    'CON/CHILD_OF': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('use_location_x', 'data.flag', 'b', (1, False), True),
        ('use_location_y', 'data.flag', 'b', (2, False), True),
        ('use_location_z', 'data.flag', 'b', (4, False), True),
        ('use_rotation_x', 'data.flag', 'b', (8, False), True),
        ('use_rotation_y', 'data.flag', 'b', (16, False), True),
        ('use_rotation_z', 'data.flag', 'b', (32, False), True),
        ('use_scale_x', 'data.flag', 'b', (64, False), True),
        ('use_scale_y', 'data.flag', 'b', (128, False), True),
        ('use_scale_z', 'data.flag', 'b', (256, False), True),
    ),
    'CON/CLAMP_TO': (
        ('target', 'data.tar', 'r', None, None),
        ('main_axis', 'data.flag', 'e', (0, {0: 'CLAMPTO_AUTO', 1: 'CLAMPTO_X', 2: 'CLAMPTO_Y', 3: 'CLAMPTO_Z'}), 'CLAMPTO_AUTO'),
        ('use_cyclic', 'data.flag2', 'b', (1, False), False),
    ),
    'CON/COPY_LOCATION': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('use_x', 'data.flag', 'b', (1, False), True),
        ('use_y', 'data.flag', 'b', (2, False), True),
        ('use_z', 'data.flag', 'b', (4, False), True),
        ('invert_x', 'data.flag', 'b', (16, False), False),
        ('invert_y', 'data.flag', 'b', (32, False), False),
        ('invert_z', 'data.flag', 'b', (64, False), False),
        ('use_offset', 'data.flag', 'b', (128, False), False),
    ),
    'CON/COPY_ROTATION': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('use_x', 'data.flag', 'b', (1, False), True),
        ('use_y', 'data.flag', 'b', (2, False), True),
        ('use_z', 'data.flag', 'b', (4, False), True),
        ('invert_x', 'data.flag', 'b', (16, False), False),
        ('invert_y', 'data.flag', 'b', (32, False), False),
        ('invert_z', 'data.flag', 'b', (64, False), False),
        ('euler_order', 'data.euler_order', 'e', (0, {0: 'AUTO', 1: 'XYZ', 2: 'XZY', 3: 'YXZ', 4: 'YZX', 5: 'ZXY', 6: 'ZYX'}), 'AUTO'),
        ('mix_mode', 'data.mix_mode', 'e', (7, {0: 'REPLACE', 1: 'OFFSET', 2: 'ADD', 3: 'BEFORE', 4: 'AFTER'}), 'REPLACE'),
    ),
    'CON/COPY_SCALE': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('use_x', 'data.flag', 'b', (1, False), True),
        ('use_y', 'data.flag', 'b', (2, False), True),
        ('use_z', 'data.flag', 'b', (4, False), True),
        ('power', 'data.power', 'v', None, 1.0),
        ('use_make_uniform', 'data.flag', 'b', (32, False), False),
        ('use_offset', 'data.flag', 'b', (8, False), False),
        ('use_add', 'data.flag', 'b', (16, True), False),
    ),
    'CON/COPY_TRANSFORMS': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('remove_target_shear', 'data.flag', 'b', (1, False), False),
        ('mix_mode', 'data.mix_mode', 'e', (0, {0: 'REPLACE', 1: 'BEFORE', 2: 'AFTER', 3: 'BEFORE_SPLIT', 4: 'AFTER_SPLIT', 5: 'BEFORE_FULL', 6: 'AFTER_FULL'}), 'REPLACE'),
    ),
    'CON/DAMPED_TRACK': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('track_axis', 'data.trackflag', 'e', (0, {0: 'TRACK_X', 1: 'TRACK_Y', 2: 'TRACK_Z', 3: 'TRACK_NEGATIVE_X', 4: 'TRACK_NEGATIVE_Y', 5: 'TRACK_NEGATIVE_Z'}), 'TRACK_Y'),
    ),
    'CON/FLOOR': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('floor_location', 'data.minmaxflag', 'e', (0, {0: 'FLOOR_X', 1: 'FLOOR_Y', 2: 'FLOOR_Z', 3: 'FLOOR_NEGATIVE_X', 4: 'FLOOR_NEGATIVE_Y', 5: 'FLOOR_NEGATIVE_Z'}), 'FLOOR_Z'),
        ('use_rotation', 'data.flag', 'b', (4, False), False),
        ('offset', 'data.offset', 'v', None, 0.0),
    ),
    'CON/FOLLOW_PATH': (
        ('target', 'data.tar', 'r', None, None),
        ('offset', 'data.offset', 'v', None, 0.0),
        ('offset_factor', 'data.offset_fac', 'v', None, 0.0),
        ('forward_axis', 'data.trackflag', 'e', (0, {0: 'FORWARD_X', 1: 'FORWARD_Y', 2: 'FORWARD_Z', 3: 'TRACK_NEGATIVE_X', 4: 'TRACK_NEGATIVE_Y', 5: 'TRACK_NEGATIVE_Z'}), 'FORWARD_Y'),
        ('up_axis', 'data.upflag', 'e', (0, {0: 'UP_X', 1: 'UP_Y', 2: 'UP_Z'}), 'UP_Z'),
        ('use_curve_follow', 'data.followflag', 'b', (1, False), False),
        ('use_fixed_location', 'data.followflag', 'b', (2, False), False),
        ('use_curve_radius', 'data.followflag', 'b', (4, False), False),
    ),
    'CON/FOLLOW_TRACK': (
        ('track', 'data.track', 's', None, ''),
        ('use_active_clip', 'data.flag', 'b', (1, False), None),
        ('use_3d_position', 'data.flag', 'b', (2, False), False),
        ('object', 'data.object', 's', None, ''),
        ('camera', 'data.camera', 'r', None, None),
        ('depth_object', 'data.depth_ob', 'r', None, None),
        ('frame_method', 'data.frame_method', 'e', (0, {0: 'STRETCH', 1: 'FIT', 2: 'CROP'}), 'STRETCH'),
        ('use_undistorted_position', 'data.flag', 'b', (4, False), False),
    ),
    'CON/GEOMETRY_ATTRIBUTE': (
        ('target', 'data.target', 'r', None, None),
        ('attribute_name', 'data.attribute_name', 's', None, 'position'),
        ('domain', 'data.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'FACE_CORNER', 4: 'CURVE', 5: 'INSTANCE'}), 'POINT'),
        ('apply_target_transform', 'data.apply_target_transform', 'b', (1, False), False),
        ('data_type', 'data.data_type', 'e', (0, {0: 'VECTOR', 1: 'QUATERNION', 2: 'FLOAT4X4'}), 'VECTOR'),
        ('sample_index', 'data.sample_index', 'v', None, 0),
        ('mix_loc', 'data.flags', 'b', (2, False), True),
        ('mix_rot', 'data.flags', 'b', (4, False), True),
        ('mix_scl', 'data.flags', 'b', (8, False), True),
        ('mix_mode', 'data.mix_mode', 'e', (0, {0: 'REPLACE', 1: 'BEFORE_SPLIT', 2: 'AFTER_SPLIT', 3: 'BEFORE_FULL', 4: 'AFTER_FULL'}), 'REPLACE'),
    ),
    'CON/IK': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('iterations', 'data.iterations', 'v', None, 500),
        ('pole_target', 'data.poletar', 'r', None, None),
        ('pole_subtarget', 'data.polesubtarget', 's', None, ''),
        ('pole_angle', 'data.poleangle', 'v', None, 0.0),
        ('weight', 'data.weight', 'v', None, 1.0),
        ('orient_weight', 'data.orientweight', 'v', None, 1.0),
        ('chain_count', 'data.rootbone', 'v', None, 0),
        ('use_tail', 'data.flag', 'b', (1, False), True),
        ('reference_axis', 'data.flag', 'e', (16384, {0: 'BONE', 16384: 'TARGET'}), 'BONE'),
        ('use_location', 'data.flag', 'b', (32, False), True),
        ('lock_location_x', 'data.flag', 'b', (256, True), True),
        ('lock_location_y', 'data.flag', 'b', (512, True), True),
        ('lock_location_z', 'data.flag', 'b', (1024, True), True),
        ('use_rotation', 'data.flag', 'b', (2, False), False),
        ('lock_rotation_x', 'data.flag', 'b', (2048, True), True),
        ('lock_rotation_y', 'data.flag', 'b', (4096, True), True),
        ('lock_rotation_z', 'data.flag', 'b', (8192, True), True),
        ('use_stretch', 'data.flag', 'b', (16, False), True),
        ('ik_type', 'data.type', 'e', (0, {0: 'COPY_POSE', 1: 'DISTANCE'}), 'COPY_POSE'),
        ('limit_mode', 'data.mode', 'e', (0, {0: 'LIMITDIST_INSIDE', 1: 'LIMITDIST_OUTSIDE', 2: 'LIMITDIST_ONSURFACE'}), 'LIMITDIST_INSIDE'),
        ('distance', 'data.dist', 'v', None, 1.0),
    ),
    'CON/LIMIT_DISTANCE': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('distance', 'data.dist', 'v', None, 0.0),
        ('limit_mode', 'data.mode', 'e', (0, {0: 'LIMITDIST_INSIDE', 1: 'LIMITDIST_OUTSIDE', 2: 'LIMITDIST_ONSURFACE'}), 'LIMITDIST_INSIDE'),
        ('use_transform_limit', 'data.flag', 'b', (2, False), False),
    ),
    'CON/LIMIT_LOCATION': (
        ('use_min_x', 'data.flag', 'b', (1, False), False),
        ('use_min_y', 'data.flag', 'b', (4, False), False),
        ('use_min_z', 'data.flag', 'b', (16, False), False),
        ('use_max_x', 'data.flag', 'b', (2, False), False),
        ('use_max_y', 'data.flag', 'b', (8, False), False),
        ('use_max_z', 'data.flag', 'b', (32, False), False),
        ('min_x', 'data.xmin', 'v', None, 0.0),
        ('min_y', 'data.ymin', 'v', None, 0.0),
        ('min_z', 'data.zmin', 'v', None, 0.0),
        ('max_x', 'data.xmax', 'v', None, 0.0),
        ('max_y', 'data.ymax', 'v', None, 0.0),
        ('max_z', 'data.zmax', 'v', None, 0.0),
        ('use_transform_limit', 'data.flag2', 'b', (2, False), False),
    ),
    'CON/LIMIT_ROTATION': (
        ('use_limit_x', 'data.flag', 'b', (1, False), False),
        ('use_limit_y', 'data.flag', 'b', (2, False), False),
        ('use_limit_z', 'data.flag', 'b', (4, False), False),
        ('min_x', 'data.xmin', 'v', None, 0.0),
        ('min_y', 'data.ymin', 'v', None, 0.0),
        ('min_z', 'data.zmin', 'v', None, 0.0),
        ('max_x', 'data.xmax', 'v', None, 0.0),
        ('max_y', 'data.ymax', 'v', None, 0.0),
        ('max_z', 'data.zmax', 'v', None, 0.0),
        ('euler_order', 'data.euler_order', 'e', (0, {0: 'AUTO', 1: 'XYZ', 2: 'XZY', 3: 'YXZ', 4: 'YZX', 5: 'ZXY', 6: 'ZYX'}), 'AUTO'),
        ('use_transform_limit', 'data.flag2', 'b', (2, False), False),
        ('use_legacy_behavior', 'data.flag', 'b', (8, False), False),
    ),
    'CON/LIMIT_SCALE': (
        ('use_min_x', 'data.flag', 'b', (1, False), False),
        ('use_min_y', 'data.flag', 'b', (4, False), False),
        ('use_min_z', 'data.flag', 'b', (16, False), False),
        ('use_max_x', 'data.flag', 'b', (2, False), False),
        ('use_max_y', 'data.flag', 'b', (8, False), False),
        ('use_max_z', 'data.flag', 'b', (32, False), False),
        ('min_x', 'data.xmin', 'v', None, 0.0),
        ('min_y', 'data.ymin', 'v', None, 0.0),
        ('min_z', 'data.zmin', 'v', None, 0.0),
        ('max_x', 'data.xmax', 'v', None, 0.0),
        ('max_y', 'data.ymax', 'v', None, 0.0),
        ('max_z', 'data.zmax', 'v', None, 0.0),
        ('use_transform_limit', 'data.flag2', 'b', (2, False), False),
    ),
    'CON/LOCKED_TRACK': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('track_axis', 'data.trackflag', 'e', (0, {0: 'TRACK_X', 1: 'TRACK_Y', 2: 'TRACK_Z', 3: 'TRACK_NEGATIVE_X', 4: 'TRACK_NEGATIVE_Y', 5: 'TRACK_NEGATIVE_Z'}), 'TRACK_Y'),
        ('lock_axis', 'data.lockflag', 'e', (0, {0: 'LOCK_X', 1: 'LOCK_Y', 2: 'LOCK_Z'}), 'LOCK_Z'),
    ),
    'CON/MAINTAIN_VOLUME': (
        ('free_axis', 'data.flag', 'e', (0, {0: 'SAMEVOL_X', 1: 'SAMEVOL_Y', 2: 'SAMEVOL_Z'}), 'SAMEVOL_Y'),
        ('mode', 'data.mode', 'e', (0, {0: 'STRICT', 1: 'UNIFORM', 2: 'SINGLE_AXIS'}), 'STRICT'),
        ('volume', 'data.volume', 'v', None, 1.0),
    ),
    'CON/OBJECT_SOLVER': (
        ('use_active_clip', 'data.flag', 'b', (1, False), None),
        ('object', 'data.object', 's', None, ''),
        ('camera', 'data.camera', 'r', None, None),
    ),
    'CON/PIVOT': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('use_relative_location', 'data.flag', 'b', (1, True), True),
        ('offset', 'data.offset', 'v', None, (0.0, 0.0, 0.0)),
        ('rotation_range', 'data.rotAxis', 'e', (0, {-1: 'ALWAYS_ACTIVE', 0: 'NX', 1: 'NY', 2: 'NZ', 3: 'X', 4: 'Y', 5: 'Z'}), 'NX'),
    ),
    'CON/SHRINKWRAP': (
        ('target', 'data.target', 'r', None, None),
        ('shrinkwrap_type', 'data.shrinkType', 'e', (0, {0: 'NEAREST_SURFACE', 1: 'PROJECT', 2: 'NEAREST_VERTEX', 3: 'TARGET_PROJECT'}), 'NEAREST_SURFACE'),
        ('wrap_mode', 'data.shrinkMode', 'e', (0, {0: 'ON_SURFACE', 1: 'INSIDE', 2: 'OUTSIDE', 3: 'OUTSIDE_SURFACE', 4: 'ABOVE_SURFACE'}), 'ON_SURFACE'),
        ('distance', 'data.dist', 'v', None, 0.0),
        ('project_axis', 'data.projAxis', 'e', (0, {0: 'POS_X', 1: 'POS_Y', 2: 'POS_Z', 3: 'NEG_X', 4: 'NEG_Y', 5: 'NEG_Z'}), 'POS_Z'),
        ('project_axis_space', 'data.projAxisSpace', 'e', (0, {0: 'WORLD', 1: 'LOCAL', 5: 'CUSTOM'}), 'LOCAL'),
        ('project_limit', 'data.projLimit', 'v', None, 0.0),
        ('use_project_opposite', 'data.flag', 'b', (1, False), False),
        ('cull_face', 'data.flag', 'e', (24, {0: 'OFF', 8: 'FRONT', 16: 'BACK'}), 'OFF'),
        ('use_invert_cull', 'data.flag', 'b', (2, False), False),
        ('use_track_normal', 'data.flag', 'b', (4, False), False),
        ('track_axis', 'data.trackAxis', 'e', (0, {0: 'TRACK_X', 1: 'TRACK_Y', 2: 'TRACK_Z', 3: 'TRACK_NEGATIVE_X', 4: 'TRACK_NEGATIVE_Y', 5: 'TRACK_NEGATIVE_Z'}), 'TRACK_X'),
    ),
    'CON/SPLINE_IK': (
        ('target', 'data.tar', 'r', None, None),
        ('chain_count', 'data.chainlen', 'v', None, 1),
        ('use_chain_offset', 'data.flag', 'b', (2, False), False),
        ('use_even_divisions', 'data.flag', 'b', (8, False), False),
        ('use_curve_radius', 'data.flag', 'b', (16, True), True),
        ('xz_scale_mode', 'data.xzScaleMode', 'e', (0, {0: 'NONE', 1: 'BONE_ORIGINAL', 2: 'INVERSE_PRESERVE', 3: 'VOLUME_PRESERVE'}), 'NONE'),
        ('y_scale_mode', 'data.yScaleMode', 'e', (0, {0: 'NONE', 1: 'FIT_CURVE', 2: 'BONE_ORIGINAL'}), 'FIT_CURVE'),
        ('use_original_scale', 'data.flag', 'b', (128, False), True),
        ('bulge', 'data.bulge', 'v', None, 1.0),
        ('use_bulge_min', 'data.flag', 'b', (32, False), False),
        ('use_bulge_max', 'data.flag', 'b', (64, False), False),
        ('bulge_min', 'data.bulge_min', 'v', None, 1.0),
        ('bulge_max', 'data.bulge_max', 'v', None, 1.0),
        ('bulge_smooth', 'data.bulge_smooth', 'v', None, 0.0),
    ),
    'CON/STRETCH_TO': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('volume', 'data.volmode', 'e', (0, {0: 'VOLUME_XZX', 1: 'VOLUME_X', 2: 'VOLUME_Z', 3: 'NO_VOLUME'}), 'VOLUME_XZX'),
        ('keep_axis', 'data.plane', 'e', (0, {0: 'PLANE_X', 1: 'SWING_Y', 2: 'PLANE_Z'}), 'SWING_Y'),
        ('rest_length', 'data.orglength', 'v', None, 0.0),
        ('bulge', 'data.bulge', 'v', None, 1.0),
        ('use_bulge_min', 'data.flag', 'b', (1, False), False),
        ('use_bulge_max', 'data.flag', 'b', (2, False), False),
        ('bulge_min', 'data.bulge_min', 'v', None, 1.0),
        ('bulge_max', 'data.bulge_max', 'v', None, 1.0),
        ('bulge_smooth', 'data.bulge_smooth', 'v', None, 0.0),
    ),
    'CON/TRACK_TO': (
        ('head_tail', 'headtail', 'v', None, 0.0),
        ('use_bbone_shape', 'flag', 'b', (1024, False), False),
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('track_axis', 'data.reserved1', 'e', (0, {0: 'TRACK_X', 1: 'TRACK_Y', 2: 'TRACK_Z', 3: 'TRACK_NEGATIVE_X', 4: 'TRACK_NEGATIVE_Y', 5: 'TRACK_NEGATIVE_Z'}), 'TRACK_NEGATIVE_Z'),
        ('up_axis', 'data.reserved2', 'e', (0, {0: 'UP_X', 1: 'UP_Y', 2: 'UP_Z'}), 'UP_Y'),
        ('use_target_z', 'data.flags', 'b', (1, False), False),
    ),
    'CON/TRANSFORM': (
        ('target', 'data.tar', 'r', None, None),
        ('subtarget', 'data.subtarget', 's', None, ''),
        ('map_from', 'data.from_', 'e', (0, {0: 'LOCATION', 1: 'ROTATION', 2: 'SCALE'}), 'LOCATION'),
        ('map_to', 'data.to', 'e', (0, {0: 'LOCATION', 1: 'ROTATION', 2: 'SCALE'}), 'LOCATION'),
        ('map_to_x_from', 'data.map.0', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('map_to_y_from', 'data.map.1', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Y'),
        ('map_to_z_from', 'data.map.2', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('use_motion_extrapolate', 'data.expo', 'b', (1, False), False),
        ('from_rotation_mode', 'data.from_rotation_mode', 'e', (0, {0: 'AUTO', 1: 'XYZ', 2: 'XZY', 3: 'YXZ', 4: 'YZX', 5: 'ZXY', 6: 'ZYX', 7: 'QUATERNION', 8: 'SWING_TWIST_X', 9: 'SWING_TWIST_Y', 10: 'SWING_TWIST_Z'}), 'AUTO'),
        ('to_euler_order', 'data.to_euler_order', 'e', (0, {0: 'AUTO', 1: 'XYZ', 2: 'XZY', 3: 'YXZ', 4: 'YZX', 5: 'ZXY', 6: 'ZYX'}), 'AUTO'),
        ('from_min_x', 'data.from_min.0', 'v', None, 0.0),
        ('from_min_y', 'data.from_min.1', 'v', None, 0.0),
        ('from_min_z', 'data.from_min.2', 'v', None, 0.0),
        ('from_max_x', 'data.from_max.0', 'v', None, 0.0),
        ('from_max_y', 'data.from_max.1', 'v', None, 0.0),
        ('from_max_z', 'data.from_max.2', 'v', None, 0.0),
        ('to_min_x', 'data.to_min.0', 'v', None, 0.0),
        ('to_min_y', 'data.to_min.1', 'v', None, 0.0),
        ('to_min_z', 'data.to_min.2', 'v', None, 0.0),
        ('to_max_x', 'data.to_max.0', 'v', None, 0.0),
        ('to_max_y', 'data.to_max.1', 'v', None, 0.0),
        ('to_max_z', 'data.to_max.2', 'v', None, 0.0),
        ('mix_mode', 'data.mix_mode_loc', 'e', (0, {0: 'ADD', 1: 'REPLACE'}), 'ADD'),
        ('from_min_x_rot', 'data.from_min_rot.0', 'v', None, 0.0),
        ('from_min_y_rot', 'data.from_min_rot.1', 'v', None, 0.0),
        ('from_min_z_rot', 'data.from_min_rot.2', 'v', None, 0.0),
        ('from_max_x_rot', 'data.from_max_rot.0', 'v', None, 0.0),
        ('from_max_y_rot', 'data.from_max_rot.1', 'v', None, 0.0),
        ('from_max_z_rot', 'data.from_max_rot.2', 'v', None, 0.0),
        ('to_min_x_rot', 'data.to_min_rot.0', 'v', None, 0.0),
        ('to_min_y_rot', 'data.to_min_rot.1', 'v', None, 0.0),
        ('to_min_z_rot', 'data.to_min_rot.2', 'v', None, 0.0),
        ('to_max_x_rot', 'data.to_max_rot.0', 'v', None, 0.0),
        ('to_max_y_rot', 'data.to_max_rot.1', 'v', None, 0.0),
        ('to_max_z_rot', 'data.to_max_rot.2', 'v', None, 0.0),
        ('mix_mode_rot', 'data.mix_mode_rot', 'e', (0, {0: 'ADD', 1: 'REPLACE', 2: 'BEFORE', 3: 'AFTER'}), 'ADD'),
        ('from_min_x_scale', 'data.from_min_scale.0', 'v', None, 1.0),
        ('from_min_y_scale', 'data.from_min_scale.1', 'v', None, 1.0),
        ('from_min_z_scale', 'data.from_min_scale.2', 'v', None, 1.0),
        ('from_max_x_scale', 'data.from_max_scale.0', 'v', None, 1.0),
        ('from_max_y_scale', 'data.from_max_scale.1', 'v', None, 1.0),
        ('from_max_z_scale', 'data.from_max_scale.2', 'v', None, 1.0),
        ('to_min_x_scale', 'data.to_min_scale.0', 'v', None, 1.0),
        ('to_min_y_scale', 'data.to_min_scale.1', 'v', None, 1.0),
        ('to_min_z_scale', 'data.to_min_scale.2', 'v', None, 1.0),
        ('to_max_x_scale', 'data.to_max_scale.0', 'v', None, 1.0),
        ('to_max_y_scale', 'data.to_max_scale.1', 'v', None, 1.0),
        ('to_max_z_scale', 'data.to_max_scale.2', 'v', None, 1.0),
        ('mix_mode_scale', 'data.mix_mode_scale', 'e', (0, {0: 'REPLACE', 1: 'MULTIPLY'}), 'REPLACE'),
    ),
    'CON/TRANSFORM_CACHE': (
        ('object_path', 'data.object_path', 's', None, ''),
    ),
    'CURVE/*': (
        ('path_duration', 'pathlen', 'v', None, 100),
        ('use_path', 'flag', 'b', (8, False), False),
        ('use_path_follow', 'flag', 'b', (16, False), False),
        ('use_path_clamp', 'flag', 'b', (32, False), False),
        ('use_stretch', 'flag', 'b', (128, False), False),
        ('use_deform_bounds', 'flag', 'b', (64, True), False),
        ('use_radius', 'flag', 'b', (4096, False), True),
        ('bevel_mode', 'bevel_mode', 'e', (0, {0: 'ROUND', 1: 'OBJECT', 2: 'PROFILE'}), 'ROUND'),
        ('bevel_resolution', 'bevresol', 'v', None, 4),
        ('offset', 'width', 'O', -1.0, 0.0),
        ('extrude', 'ext1', 'v', None, 0.0),
        ('bevel_depth', 'ext2', 'v', None, 0.0),
        ('render_resolution_u', 'resolu_ren', 'v', None, 0),
        ('render_resolution_v', 'resolv_ren', 'v', None, 0),
        ('eval_time', 'ctime', 'v', None, 0.0),
        ('bevel_object', 'bevobj', 'r', None, None),
        ('taper_object', 'taperobj', 'r', None, None),
        ('twist_mode', 'twist_mode', 'e', (0, {0: 'Z_UP', 3: 'MINIMUM', 4: 'TANGENT'}), 'MINIMUM'),
        ('taper_radius_mode', 'taper_radius_mode', 'e', (0, {0: 'OVERRIDE', 1: 'MULTIPLY', 2: 'ADD'}), 'OVERRIDE'),
        ('bevel_factor_mapping_start', 'bevfac1_mapping', 'e', (0, {0: 'RESOLUTION', 1: 'SEGMENTS', 2: 'SPLINE'}), 'RESOLUTION'),
        ('bevel_factor_mapping_end', 'bevfac2_mapping', 'e', (0, {0: 'RESOLUTION', 1: 'SEGMENTS', 2: 'SPLINE'}), 'RESOLUTION'),
        ('twist_smooth', 'twist_smooth', 'v', None, 0.0),
        ('use_fill_caps', 'flag', 'b', (16384, False), False),
        ('use_map_taper', 'flag', 'b', (32768, False), False),
        ('use_auto_texspace', 'texflag', 'b', (1, False), True),
        ('bevel_factor_start', 'bevfac1', 'v', None, 0.0),
        ('bevel_factor_end', 'bevfac2', 'v', None, 1.0),
    ),
    'CURVE/CURVE': (
        ('resolution_u', 'resolu', 'v', None, 12),
        ('resolution_v', 'resolv', 'v', None, 12),
        ('dimensions', 'flag', 'e', (1, {0: '2D', 1: '3D'}), '2D'),
        ('fill_mode', 'flag', 'e', (6, {0: 'NONE', 2: 'FRONT', 4: 'BACK', 6: 'BOTH'}), 'NONE'),
    ),
    'CURVE/FONT': (
        ('resolution_u', 'resolu', 'v', None, 12),
        ('resolution_v', 'resolv', 'v', None, 12),
        ('dimensions', 'flag', 'e', (1, {0: '2D', 1: '3D'}), '2D'),
        ('fill_mode', 'flag', 'e', (6, {0: 'NONE', 2: 'FRONT', 4: 'BACK', 6: 'BOTH'}), 'BOTH'),
        ('align_x', 'spacemode', 'e', (0, {0: 'LEFT', 1: 'CENTER', 2: 'RIGHT', 3: 'JUSTIFY', 4: 'FLUSH'}), 'LEFT'),
        ('align_y', 'align_y', 'e', (0, {0: 'TOP_BASELINE', 1: 'TOP', 2: 'CENTER', 3: 'BOTTOM_BASELINE', 4: 'BOTTOM'}), 'TOP_BASELINE'),
        ('overflow', 'overflow', 'e', (0, {0: 'NONE', 1: 'SCALE', 2: 'TRUNCATE'}), 'NONE'),
        ('size', 'fsize', 'v', None, 1.0),
        ('small_caps_scale', 'smallcaps_scale', 'v', None, 0.75),
        ('space_line', 'linedist', 'v', None, 1.0),
        ('space_word', 'wordspace', 'v', None, 1.0),
        ('space_character', 'spacing', 'v', None, 1.0),
        ('shear', 'shear', 'v', None, 0.0),
        ('offset_x', 'xof', 'v', None, 0.0),
        ('offset_y', 'yof', 'v', None, 0.0),
        ('underline_position', 'ulpos', 'v', None, 0.0),
        ('underline_height', 'ulheight', 'v', None, 0.05),
        ('active_textbox', 'actbox', 'v', None, 1),
        ('family', 'family', 's', None, ''),
        ('follow_curve', 'textoncurve', 'r', None, None),
        ('use_fast_edit', 'flag', 'b', (512, False), False),
    ),
    'CURVE/SURFACE': (
        ('resolution_u', 'resolu', 'v', None, 4),
        ('resolution_v', 'resolv', 'v', None, 4),
        ('dimensions', 'flag', 'e', (1, {0: '2D', 1: '3D'}), '3D'),
        ('fill_mode', 'flag', 'e', (6, {0: 'FULL', 2: 'FRONT', 4: 'BACK', 6: 'HALF'}), 'FULL'),
    ),
    'FIELD': (
        ('type', 'pd.forcefield', 'e', (0, {0: 'NONE', 1: 'FORCE', 2: 'VORTEX', 3: 'MAGNET', 4: 'WIND', 5: 'GUIDE', 6: 'TEXTURE', 7: 'HARMONIC', 8: 'CHARGE', 9: 'LENNARDJ', 10: 'BOID', 11: 'TURBULENCE', 12: 'DRAG', 13: 'FLUID_FLOW'}), 'FORCE'),
        ('shape', 'pd.shape', 'e', (0, {0: 'POINT', 1: 'PLANE', 2: 'SURFACE', 3: 'POINTS', 4: 'LINE'}), 'POINT'),
        ('falloff_type', 'pd.falloff', 'e', (0, {0: 'SPHERE', 1: 'TUBE', 2: 'CONE'}), 'SPHERE'),
        ('texture_mode', 'pd.tex_mode', 'e', (0, {0: 'RGB', 1: 'GRADIENT', 2: 'CURL'}), 'RGB'),
        ('z_direction', 'pd.zdir', 'e', (0, {0: 'BOTH', 1: 'POSITIVE', 2: 'NEGATIVE'}), 'BOTH'),
        ('strength', 'pd.f_strength', 'v', None, 1.0),
        ('linear_drag', 'pd.f_strength', 'v', None, 1.0),
        ('harmonic_damping', 'pd.f_damp', 'v', None, 1.0),
        ('quadratic_drag', 'pd.f_damp', 'v', None, 1.0),
        ('flow', 'pd.f_flow', 'v', None, 0.0),
        ('wind_factor', 'pd.f_wind_factor', 'v', None, 0.0),
        ('inflow', 'pd.f_flow', 'v', None, 0.0),
        ('size', 'pd.f_size', 'v', None, 0.0),
        ('rest_length', 'pd.f_size', 'v', None, 0.0),
        ('falloff_power', 'pd.f_power', 'v', None, 0.0),
        ('distance_min', 'pd.mindist', 'v', None, 0.0),
        ('distance_max', 'pd.maxdist', 'v', None, 0.0),
        ('radial_min', 'pd.minrad', 'v', None, 0.0),
        ('radial_max', 'pd.maxrad', 'v', None, 0.0),
        ('radial_falloff', 'pd.f_power_r', 'v', None, 0.0),
        ('texture_nabla', 'pd.tex_nabla', 'v', None, 0.0),
        ('noise', 'pd.f_noise', 'v', None, 0.0),
        ('seed', 'pd.seed', 'v', None, None),
        ('use_min_distance', 'pd.flag', 'b', (256, False), False),
        ('use_max_distance', 'pd.flag', 'b', (1, False), False),
        ('use_radial_min', 'pd.flag', 'b', (1024, False), False),
        ('use_radial_max', 'pd.flag', 'b', (512, False), False),
        ('use_object_coords', 'pd.flag', 'b', (64, False), False),
        ('use_global_coords', 'pd.flag', 'b', (64, False), False),
        ('use_2d_force', 'pd.flag', 'b', (128, False), False),
        ('use_root_coords', 'pd.flag', 'b', (2048, False), False),
        ('apply_to_location', 'pd.flag', 'b', (16384, False), True),
        ('apply_to_rotation', 'pd.flag', 'b', (32768, False), True),
        ('use_absorption', 'pd.flag', 'b', (8192, False), False),
        ('use_multiple_springs', 'pd.flag', 'b', (128, False), False),
        ('use_smoke_density', 'pd.flag', 'b', (131072, False), False),
        ('use_gravity_falloff', 'pd.flag', 'b', (262144, False), False),
        ('guide_minimum', 'pd.f_strength', 'v', None, 1.0),
        ('guide_free', 'pd.free_end', 'v', None, 0.0),
        ('use_guide_path_add', 'pd.flag', 'b', (4, False), False),
        ('use_guide_path_weight', 'pd.flag', 'b', (65536, False), False),
        ('guide_clump_amount', 'pd.clump_fac', 'v', None, 0.0),
        ('guide_clump_shape', 'pd.clump_pow', 'v', None, 0.0),
        ('guide_kink_type', 'pd.kink', 'e', (0, {0: 'NONE', 1: 'CURL', 2: 'RADIAL', 3: 'WAVE', 4: 'BRAID', 5: 'ROTATION', 6: 'ROLL'}), 'NONE'),
        ('guide_kink_axis', 'pd.kink_axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('guide_kink_frequency', 'pd.kink_freq', 'v', None, 0.0),
        ('guide_kink_shape', 'pd.kink_shape', 'v', None, 0.0),
        ('guide_kink_amplitude', 'pd.kink_amp', 'v', None, 0.0),
        ('texture', 'pd.tex', 'r', None, None),
    ),
    'FLUID/DOMAIN': (
        ('domain_settings.effector_group', 'domain.effector_group', 'r', None, None),
        ('domain_settings.fluid_group', 'domain.fluid_group', 'r', None, None),
        ('domain_settings.force_collection', 'domain.force_group', 'r', None, None),
        ('domain_settings.additional_res', 'domain.adapt_res', 'v', None, 0),
        ('domain_settings.adapt_margin', 'domain.adapt_margin', 'v', None, 4),
        ('domain_settings.adapt_threshold', 'domain.adapt_threshold', 'v', None, None),
        ('domain_settings.use_adaptive_domain', 'domain.flags', 'b', (128, False), False),
        ('domain_settings.resolution_max', 'domain.maxres', 'v', None, 32),
        ('domain_settings.use_collision_border_front', 'domain.border_collisions', 'b', (2, False), False),
        ('domain_settings.use_collision_border_back', 'domain.border_collisions', 'b', (4, False), False),
        ('domain_settings.use_collision_border_right', 'domain.border_collisions', 'b', (8, False), False),
        ('domain_settings.use_collision_border_left', 'domain.border_collisions', 'b', (16, False), False),
        ('domain_settings.use_collision_border_top', 'domain.border_collisions', 'b', (32, False), False),
        ('domain_settings.use_collision_border_bottom', 'domain.border_collisions', 'b', (64, False), False),
        ('domain_settings.gravity', 'domain.gravity', 'v', None, (0.0, 0.0, -9.81)),
        ('domain_settings.domain_type', 'domain.border_collisions', 'e', (126, {0: 'GAS', 126: 'LIQUID'}), 'GAS'),
        ('domain_settings.delete_in_obstacle', 'domain.flags', 'b', (16384, False), False),
        ('domain_settings.alpha', 'domain.alpha', 'v', None, 1.0),
        ('domain_settings.beta', 'domain.beta', 'v', None, 1.0),
        ('domain_settings.dissolve_speed', 'domain.diss_speed', 'v', None, 5),
        ('domain_settings.vorticity', 'domain.vorticity', 'v', None, 0.0),
        ('domain_settings.highres_sampling', 'domain.highres_sampling', 'e', (0, {0: 'NEAREST', 1: 'LINEAR', 2: 'FULLSAMPLE'}), 'FULLSAMPLE'),
        ('domain_settings.use_dissolve_smoke', 'domain.flags', 'b', (4, False), False),
        ('domain_settings.use_dissolve_smoke_log', 'domain.flags', 'b', (8, False), True),
        ('domain_settings.burning_rate', 'domain.burning_rate', 'v', None, 0.75),
        ('domain_settings.flame_smoke', 'domain.flame_smoke', 'v', None, 1.0),
        ('domain_settings.flame_vorticity', 'domain.flame_vorticity', 'v', None, 0.5),
        ('domain_settings.flame_ignition', 'domain.flame_ignition', 'v', None, 1.5),
        ('domain_settings.flame_max_temp', 'domain.flame_max_temp', 'v', None, 3.0),
        ('domain_settings.flame_smoke_color', 'domain.flame_smoke_color', 'v', None, (0.7, 0.7, 0.7)),
        ('domain_settings.noise_strength', 'domain.noise_strength', 'v', None, 1.0),
        ('domain_settings.noise_pos_scale', 'domain.noise_pos_scale', 'v', None, 2.0),
        ('domain_settings.noise_time_anim', 'domain.noise_time_anim', 'v', None, 0.1),
        ('domain_settings.noise_scale', 'domain.noise_scale', 'v', None, 2),
        ('domain_settings.use_noise', 'domain.flags', 'b', (2, False), False),
        ('domain_settings.simulation_method', 'domain.simulation_method', 'e', (0, {1: 'FLIP', 2: 'APIC'}), 'FLIP'),
        ('domain_settings.flip_ratio', 'domain.flip_ratio', 'v', None, 0.97),
        ('domain_settings.particle_randomness', 'domain.particle_randomness', 'v', None, 0.1),
        ('domain_settings.particle_number', 'domain.particle_number', 'v', None, 2),
        ('domain_settings.particle_min', 'domain.particle_minimum', 'v', None, 8),
        ('domain_settings.particle_max', 'domain.particle_maximum', 'v', None, 16),
        ('domain_settings.particle_radius', 'domain.particle_radius', 'v', None, 1.0),
        ('domain_settings.particle_band_width', 'domain.particle_band_width', 'v', None, 3.0),
        ('domain_settings.use_fractions', 'domain.flags', 'b', (8192, False), False),
        ('domain_settings.fractions_threshold', 'domain.fractions_threshold', 'v', None, 0.05),
        ('domain_settings.fractions_distance', 'domain.fractions_distance', 'v', None, 0.5),
        ('domain_settings.sys_particle_maximum', 'domain.sys_particle_maximum', 'v', None, 0),
        ('domain_settings.use_viscosity', 'domain.flags', 'b', (131072, False), False),
        ('domain_settings.viscosity_value', 'domain.viscosity_value', 'v', None, 0.05),
        ('domain_settings.use_diffusion', 'domain.flags', 'b', (32768, False), False),
        ('domain_settings.surface_tension', 'domain.surface_tension', 'v', None, 0.0),
        ('domain_settings.viscosity_base', 'domain.viscosity_base', 'v', None, 1.0),
        ('domain_settings.viscosity_exponent', 'domain.viscosity_exponent', 'v', None, 6),
        ('domain_settings.mesh_concave_upper', 'domain.mesh_concave_upper', 'v', None, 3.5),
        ('domain_settings.mesh_concave_lower', 'domain.mesh_concave_lower', 'v', None, 0.4),
        ('domain_settings.mesh_smoothen_pos', 'domain.mesh_smoothen_pos', 'v', None, 1),
        ('domain_settings.mesh_smoothen_neg', 'domain.mesh_smoothen_neg', 'v', None, 1),
        ('domain_settings.mesh_scale', 'domain.mesh_scale', 'v', None, 2),
        ('domain_settings.mesh_generator', 'domain.mesh_generator', 'e', (0, {0: 'IMPROVED', 1: 'UNION'}), 'IMPROVED'),
        ('domain_settings.use_mesh', 'domain.flags', 'b', (512, False), True),
        ('domain_settings.use_speed_vectors', 'domain.flags', 'b', (2048, False), False),
        ('domain_settings.mesh_particle_radius', 'domain.mesh_particle_radius', 'v', None, 2.0),
        ('domain_settings.sndparticle_potential_min_wavecrest', 'domain.sndparticle_tau_min_wc', 'v', None, 2.0),
        ('domain_settings.sndparticle_potential_max_wavecrest', 'domain.sndparticle_tau_max_wc', 'v', None, 8.0),
        ('domain_settings.sndparticle_potential_min_trappedair', 'domain.sndparticle_tau_min_ta', 'v', None, 5.0),
        ('domain_settings.sndparticle_potential_max_trappedair', 'domain.sndparticle_tau_max_ta', 'v', None, 20.0),
        ('domain_settings.sndparticle_potential_min_energy', 'domain.sndparticle_tau_min_k', 'v', None, 1.0),
        ('domain_settings.sndparticle_potential_max_energy', 'domain.sndparticle_tau_max_k', 'v', None, 5.0),
        ('domain_settings.sndparticle_sampling_wavecrest', 'domain.sndparticle_k_wc', 'v', None, 200),
        ('domain_settings.sndparticle_sampling_trappedair', 'domain.sndparticle_k_ta', 'v', None, 40),
        ('domain_settings.sndparticle_bubble_buoyancy', 'domain.sndparticle_k_b', 'v', None, 0.5),
        ('domain_settings.sndparticle_bubble_drag', 'domain.sndparticle_k_d', 'v', None, 0.6),
        ('domain_settings.sndparticle_life_min', 'domain.sndparticle_l_min', 'v', None, 10.0),
        ('domain_settings.sndparticle_life_max', 'domain.sndparticle_l_max', 'v', None, 25.0),
        ('domain_settings.sndparticle_boundary', 'domain.sndparticle_boundary', 'e', (0, {0: 'DELETE', 1: 'PUSHOUT'}), 'DELETE'),
        ('domain_settings.sndparticle_combined_export', 'domain.particle_type', 'e', (14, {0: 'OFF', 6: 'SPRAY_BUBBLES', 10: 'SPRAY_FOAM', 12: 'FOAM_BUBBLES', 14: 'SPRAY_FOAM_BUBBLES'}), 'OFF'),
        ('domain_settings.sndparticle_potential_radius', 'domain.sndparticle_potential_radius', 'v', None, 2),
        ('domain_settings.sndparticle_update_radius', 'domain.sndparticle_update_radius', 'v', None, 2),
        ('domain_settings.particle_scale', 'domain.particle_scale', 'v', None, 1),
        ('domain_settings.use_spray_particles', 'domain.particle_type', 'b', (2, False), False),
        ('domain_settings.use_bubble_particles', 'domain.particle_type', 'b', (4, False), False),
        ('domain_settings.use_foam_particles', 'domain.particle_type', 'b', (8, False), False),
        ('domain_settings.use_tracer_particles', 'domain.particle_type', 'b', (16, False), False),
        ('domain_settings.guide_alpha', 'domain.guiding_alpha', 'v', None, 2.0),
        ('domain_settings.guide_beta', 'domain.guiding_beta', 'v', None, 5),
        ('domain_settings.guide_vel_factor', 'domain.guiding_vel_factor', 'v', None, 2.0),
        ('domain_settings.guide_source', 'domain.guiding_source', 'e', (0, {0: 'DOMAIN', 1: 'EFFECTOR'}), 'DOMAIN'),
        ('domain_settings.use_guide', 'domain.flags', 'b', (1024, False), False),
        ('domain_settings.export_manta_script', 'domain.flags', 'b', (4096, False), False),
        ('domain_settings.openvdb_data_depth', 'domain.openvdb_data_depth', 'e', (0, {0: '16', 1: '32'}), '16'),
        ('domain_settings.time_scale', 'domain.time_scale', 'v', None, 1.0),
        ('domain_settings.use_adaptive_timesteps', 'domain.flags', 'b', (256, False), True),
        ('domain_settings.cfl_condition', 'domain.cfl_condition', 'v', None, 2.0),
        ('domain_settings.timesteps_min', 'domain.timesteps_minimum', 'v', None, 1),
        ('domain_settings.timesteps_max', 'domain.timesteps_maximum', 'v', None, 4),
        ('domain_settings.use_slice', 'domain.axis_slice_method', 'b', (1, False), False),
        ('domain_settings.slice_axis', 'domain.slice_axis', 'e', (0, {0: 'AUTO', 1: 'X', 2: 'Y', 3: 'Z'}), 'AUTO'),
        ('domain_settings.slice_per_voxel', 'domain.slice_per_voxel', 'v', None, 5.0),
        ('domain_settings.slice_depth', 'domain.slice_depth', 'v', None, 0.5),
        ('domain_settings.display_thickness', 'domain.display_thickness', 'v', None, 1.0),
        ('domain_settings.display_interpolation', 'domain.interp_method', 'e', (0, {0: 'LINEAR', 1: 'CUBIC', 2: 'CLOSEST'}), 'LINEAR'),
        ('domain_settings.show_gridlines', 'domain.show_gridlines', 'b', (1, False), False),
        ('domain_settings.show_velocity', 'domain.draw_velocity', 'b', (1, False), False),
        ('domain_settings.vector_display_type', 'domain.vector_draw_type', 'e', (0, {0: 'NEEDLE', 1: 'STREAMLINE', 2: 'MAC'}), 'NEEDLE'),
        ('domain_settings.vector_field', 'domain.vector_field', 'e', (0, {0: 'FLUID_VELOCITY', 1: 'GUIDE_VELOCITY', 2: 'FORCE'}), 'FLUID_VELOCITY'),
        ('domain_settings.vector_scale_with_magnitude', 'domain.vector_scale_with_magnitude', 'b', (1, False), True),
        ('domain_settings.vector_show_mac_x', 'domain.vector_draw_mac_components', 'b', (1, False), True),
        ('domain_settings.vector_show_mac_y', 'domain.vector_draw_mac_components', 'b', (2, False), True),
        ('domain_settings.vector_show_mac_z', 'domain.vector_draw_mac_components', 'b', (4, False), True),
        ('domain_settings.vector_scale', 'domain.vector_scale', 'v', None, 1.0),
        ('domain_settings.use_color_ramp', 'domain.use_coba', 'b', (1, False), False),
        ('domain_settings.color_ramp_field', 'domain.coba_field', 'e', (0, {0: 'DENSITY', 1: 'HEAT', 2: 'FUEL', 4: 'FLAME', 5: 'VELOCITY_X', 6: 'VELOCITY_Y', 7: 'VELOCITY_Z', 8: 'COLOR_R', 9: 'COLOR_G', 10: 'COLOR_B', 11: 'FORCE_X', 12: 'FORCE_Y', 13: 'FORCE_Z', 18: 'FLAGS', 19: 'PRESSURE'}), 'DENSITY'),
        ('domain_settings.color_ramp_field_scale', 'domain.grid_scale', 'v', None, 1.0),
        ('domain_settings.clipping', 'domain.clipping', 'v', None, 1e-06),
        ('domain_settings.gridlines_color_field', 'domain.gridlines_color_field', 'e', (0, {0: 'NONE', 1: 'FLAGS', 2: 'RANGE'}), 'NONE'),
        ('domain_settings.gridlines_lower_bound', 'domain.gridlines_lower_bound', 'v', None, 0.0),
        ('domain_settings.gridlines_upper_bound', 'domain.gridlines_upper_bound', 'v', None, 1.0),
        ('domain_settings.gridlines_range_color', 'domain.gridlines_range_color', 'v', None, (1.0, 0.0, 0.0, 1.0)),
        ('domain_settings.gridlines_cell_filter', 'domain.gridlines_cell_filter', 'e', (0, {0: 'NONE', 1: 'FLUID', 2: 'OBSTACLE', 4: 'EMPTY', 8: 'INFLOW', 16: 'OUTFLOW'}), 'NONE'),
        ('domain_settings.velocity_scale', 'domain.velocity_scale', 'v', None, 1.0),
        ('domain_settings.effector_weights.apply_to_hair_growing', 'domain.effector_weights.flag', 'b', (1, False), False),
        ('domain_settings.effector_weights.collection', 'domain.effector_weights.group', 'r', None, None),
        ('domain_settings.effector_weights.gravity', 'domain.effector_weights.global_gravity', 'v', None, 1.0),
        ('domain_settings.effector_weights.all', 'domain.effector_weights.weight.0', 'v', None, 1.0),
        ('domain_settings.effector_weights.force', 'domain.effector_weights.weight.1', 'v', None, 1.0),
        ('domain_settings.effector_weights.vortex', 'domain.effector_weights.weight.2', 'v', None, 1.0),
        ('domain_settings.effector_weights.magnetic', 'domain.effector_weights.weight.3', 'v', None, 1.0),
        ('domain_settings.effector_weights.wind', 'domain.effector_weights.weight.4', 'v', None, 1.0),
        ('domain_settings.effector_weights.curve_guide', 'domain.effector_weights.weight.5', 'v', None, 1.0),
        ('domain_settings.effector_weights.texture', 'domain.effector_weights.weight.6', 'v', None, 1.0),
        ('domain_settings.effector_weights.harmonic', 'domain.effector_weights.weight.7', 'v', None, 1.0),
        ('domain_settings.effector_weights.charge', 'domain.effector_weights.weight.8', 'v', None, 1.0),
        ('domain_settings.effector_weights.lennardjones', 'domain.effector_weights.weight.9', 'v', None, 1.0),
        ('domain_settings.effector_weights.boid', 'domain.effector_weights.weight.10', 'v', None, 1.0),
        ('domain_settings.effector_weights.turbulence', 'domain.effector_weights.weight.11', 'v', None, 1.0),
        ('domain_settings.effector_weights.drag', 'domain.effector_weights.weight.12', 'v', None, 1.0),
        ('domain_settings.effector_weights.smokeflow', 'domain.effector_weights.weight.13', 'v', None, 1.0),
    ),
    'FLUID/EFFECTOR': (
        ('effector_settings.effector_type', 'effector.flags', 'e', (8, {0: 'COLLISION', 8: 'GUIDE'}), 'COLLISION'),
        ('effector_settings.surface_distance', 'effector.surface_distance', 'v', None, 0.0),
        ('effector_settings.use_plane_init', 'effector.flags', 'b', (4, False), False),
        ('effector_settings.velocity_factor', 'effector.vel_multi', 'v', None, 1.0),
        ('effector_settings.guide_mode', 'effector.flags', 'e', (8, {0: 'OVERRIDE', 8: 'MAXIMUM'}), 'OVERRIDE'),
        ('effector_settings.use_effector', 'effector.flags', 'b', (2, False), True),
        ('effector_settings.subframes', 'effector.subframes', 'v', None, 0),
    ),
    'FLUID/FLOW': (
        ('flow_settings.density', 'flow.density', 'v', None, 1.0),
        ('flow_settings.smoke_color', 'flow.color', 'v', None, (0.7, 0.7, 0.7)),
        ('flow_settings.fuel_amount', 'flow.fuel_amount', 'v', None, 1.0),
        ('flow_settings.temperature', 'flow.temperature', 'v', None, 1.0),
        ('flow_settings.flow_type', 'flow.type', 'e', (0, {1: 'SMOKE', 2: 'FIRE', 3: 'BOTH', 4: 'LIQUID'}), 'SMOKE'),
        ('flow_settings.flow_behavior', 'flow.behavior', 'e', (0, {0: 'INFLOW', 1: 'OUTFLOW', 2: 'GEOMETRY'}), 'GEOMETRY'),
        ('flow_settings.flow_source', 'flow.flags', 'e', (128, {0: 'MESH', 128: 'PARTICLES'}), 'MESH'),
        ('flow_settings.use_absolute', 'flow.flags', 'b', (2, False), True),
        ('flow_settings.use_initial_velocity', 'flow.flags', 'b', (4, False), False),
        ('flow_settings.velocity_factor', 'flow.vel_multi', 'v', None, 1.0),
        ('flow_settings.velocity_normal', 'flow.vel_normal', 'v', None, 0.0),
        ('flow_settings.velocity_random', 'flow.vel_random', 'v', None, 0.0),
        ('flow_settings.velocity_coord', 'flow.vel_coord', 'v', None, (0.0, 0.0, 0.0)),
        ('flow_settings.volume_density', 'flow.volume_density', 'v', None, 0.0),
        ('flow_settings.surface_distance', 'flow.surface_distance', 'v', None, None),
        ('flow_settings.use_plane_init', 'flow.flags', 'b', (64, False), False),
        ('flow_settings.particle_size', 'flow.particle_size', 'v', None, 1.0),
        ('flow_settings.use_particle_size', 'flow.flags', 'b', (16, False), True),
        ('flow_settings.use_inflow', 'flow.flags', 'b', (32, False), True),
        ('flow_settings.subframes', 'flow.subframes', 'v', None, 0),
        ('flow_settings.density_vertex_group', 'flow.vgroup_density', 'g', None, ''),
        ('flow_settings.use_texture', 'flow.flags', 'b', (8, False), False),
        ('flow_settings.texture_map_type', 'flow.flags', 'e', (128, {0: 'AUTO', 128: 'UV'}), 'AUTO'),
        ('flow_settings.uv_layer', 'flow.uvlayer_name', 's', None, ''),
        ('flow_settings.noise_texture', 'flow.noise_texture', 'r', None, None),
        ('flow_settings.texture_size', 'flow.texture_size', 'v', None, 1.0),
        ('flow_settings.texture_offset', 'flow.texture_offset', 'v', None, 0.0),
    ),
    'FMOD/*': (
        ('mute', 'flag', 'b', (8, False), False),
        ('use_restricted_range', 'flag', 'b', (16, False), False),
        ('frame_start', 'sfra', 'v', None, 0.0),
        ('frame_end', 'efra', 'v', None, 0.0),
        ('use_influence', 'flag', 'b', (32, False), False),
        ('influence', 'influence', 'v', None, 1.0),
        ('blend_in', 'blendin', 'v', None, 0.0),
        ('blend_out', 'blendout', 'v', None, 0.0),
    ),
    'FMOD/CYCLES': (
        ('mode_before', 'data.before_mode', 'e', (0, {0: 'NONE', 1: 'REPEAT', 2: 'REPEAT_OFFSET', 3: 'MIRROR'}), 'REPEAT'),
        ('cycles_before', 'data.before_cycles', 'v', None, 0),
        ('mode_after', 'data.after_mode', 'e', (0, {0: 'NONE', 1: 'REPEAT', 2: 'REPEAT_OFFSET', 3: 'MIRROR'}), 'REPEAT'),
        ('cycles_after', 'data.after_cycles', 'v', None, 0),
    ),
    'FMOD/ENVELOPE': (
        ('reference_value', 'data.midval', 'v', None, 0.0),
        ('default_min', 'data.min', 'v', None, -1.0),
        ('default_max', 'data.max', 'v', None, 1.0),
    ),
    'FMOD/FNGENERATOR': (
        ('amplitude', 'data.amplitude', 'v', None, 1.0),
        ('phase_multiplier', 'data.phase_multiplier', 'v', None, 1.0),
        ('phase_offset', 'data.phase_offset', 'v', None, 0.0),
        ('value_offset', 'data.value_offset', 'v', None, 0.0),
        ('use_additive', 'data.flag', 'b', (1, False), False),
        ('function_type', 'data.type', 'e', (0, {0: 'SIN', 1: 'COS', 2: 'TAN', 3: 'SQRT', 4: 'LN', 5: 'SINC'}), 'SIN'),
    ),
    'FMOD/GENERATOR': (
        ('use_additive', 'data.flag', 'b', (1, False), False),
        ('mode', 'data.mode', 'e', (0, {0: 'POLYNOMIAL', 1: 'POLYNOMIAL_FACTORISED'}), 'POLYNOMIAL'),
        ('poly_order', 'data.poly_order', 'v', None, 1),
    ),
    'FMOD/LIMITS': (
        ('use_min_x', 'data.flag', 'b', (1, False), False),
        ('use_min_y', 'data.flag', 'b', (4, False), False),
        ('use_max_x', 'data.flag', 'b', (2, False), False),
        ('use_max_y', 'data.flag', 'b', (8, False), False),
        ('min_x', 'data.rect.xmin', 'v', None, 0.0),
        ('min_y', 'data.rect.ymin', 'v', None, 0.0),
        ('max_x', 'data.rect.xmax', 'v', None, 0.0),
        ('max_y', 'data.rect.ymax', 'v', None, 0.0),
    ),
    'FMOD/NOISE': (
        ('blend_type', 'data.modification', 'e', (0, {0: 'REPLACE', 1: 'ADD', 2: 'SUBTRACT', 3: 'MULTIPLY'}), 'REPLACE'),
        ('scale', 'data.size', 'v', None, 1.0),
        ('strength', 'data.strength', 'v', None, 1.0),
        ('phase', 'data.phase', 'v', None, 1.0),
        ('offset', 'data.offset', 'v', None, 0.0),
        ('lacunarity', 'data.lacunarity', 'v', None, 2.0),
        ('roughness', 'data.roughness', 'v', None, 0.5),
        ('depth', 'data.depth', 'v', None, 0),
        ('use_legacy_noise', 'data.legacy_noise', 'b', (1, False), False),
    ),
    'FMOD/STEPPED': (
        ('frame_start', 'data.start_frame', 'v', None, 0.0),
        ('frame_end', 'data.end_frame', 'v', None, 0.0),
        ('frame_step', 'data.step_size', 'v', None, 2.0),
        ('frame_offset', 'data.offset', 'v', None, 0.0),
        ('use_frame_start', 'data.flag', 'b', (1, False), False),
        ('use_frame_end', 'data.flag', 'b', (2, False), False),
    ),
    'LATTICE': (
        ('interpolation_type_u', 'typeu', 'e', (0, {0: 'KEY_LINEAR', 1: 'KEY_CARDINAL', 2: 'KEY_BSPLINE', 3: 'KEY_CATMULL_ROM'}), 'KEY_BSPLINE'),
        ('interpolation_type_v', 'typev', 'e', (0, {0: 'KEY_LINEAR', 1: 'KEY_CARDINAL', 2: 'KEY_BSPLINE', 3: 'KEY_CATMULL_ROM'}), 'KEY_BSPLINE'),
        ('interpolation_type_w', 'typew', 'e', (0, {0: 'KEY_LINEAR', 1: 'KEY_CARDINAL', 2: 'KEY_BSPLINE', 3: 'KEY_CATMULL_ROM'}), 'KEY_BSPLINE'),
        ('use_outside', 'flag', 'b', (2, False), False),
        ('vertex_group', 'vgroup', 's', None, ''),
    ),
    'LIGHT/*': (
        ('use_temperature', 'mode', 'b', (16777216, False), False),
        ('color', 'r+g+b', 'v', None, (1.0, 1.0, 1.0)),
        ('temperature', 'temperature', 'v', None, 6500.0),
        ('specular_factor', 'spec_fac', 'v', None, 1.0),
        ('diffuse_factor', 'diff_fac', 'v', None, 1.0),
        ('transmission_factor', 'transmission_fac', 'v', None, 1.0),
        ('volume_factor', 'volume_fac', 'v', None, 1.0),
        ('use_custom_distance', 'mode', 'b', (1048576, False), False),
        ('cutoff_distance', 'att_dist', 'v', None, 40.0),
        ('use_shadow', 'mode', 'b', (1, False), True),
        ('exposure', 'exposure', 'v', None, 0.0),
        ('normalize', 'mode', 'b', (33554432, True), True),
        ('use_nodes', 'use_nodes', 'b', (1, False), False),
        ('energy', 'energy_new|energy', 'v', None, 10.0),
        ('shadow_buffer_clip_start', 'clipsta', 'v', None, 0.05),
        ('shadow_soft_size', 'radius', 'v', None, 0.0),
        ('shadow_filter_radius', 'shadow_filter_radius', 'v', None, 1.0),
        ('shadow_maximum_resolution', 'shadow_maximum_resolution', 'v', None, 0.001),
        ('use_shadow_jitter', 'mode', 'b', (8388608, False), False),
        ('shadow_jitter_overblur', 'shadow_jitter_overblur', 'v', None, 10.0),
        ('use_absolute_resolution', 'mode', 'b', (4194304, False), False),
        ('shadow_buffer_bias', 'bias', 'v', None, 1.0),
        ('use_contact_shadow', 'mode', 'b', (524288, False), False),
        ('contact_shadow_distance', 'contact_dist', 'v', None, 0.2),
        ('contact_shadow_bias', 'contact_bias', 'v', None, 0.03),
        ('contact_shadow_thickness', 'contact_thickness', 'v', None, 0.2),
    ),
    'LIGHT/AREA': (
        ('shape', 'area_shape', 'e', (0, {0: 'SQUARE', 1: 'RECTANGLE', 4: 'DISK', 5: 'ELLIPSE'}), 'SQUARE'),
        ('size', 'area_size', 'v', None, 0.25),
        ('size_y', 'area_sizey', 'v', None, 0.25),
        ('spread', 'area_spread', 'v', None, 3.141593),
    ),
    'LIGHT/POINT': (
        ('use_soft_falloff', 'mode', 'b', (2097152, False), True),
    ),
    'LIGHT/SPOT': (
        ('use_square', 'mode', 'b', (128, False), False),
        ('spot_blend', 'spotblend', 'v', None, 0.15),
        ('spot_size', 'spotsize', 'v', None, 0.7853982),
        ('show_cone', 'mode', 'b', (131072, False), False),
        ('use_soft_falloff', 'mode', 'b', (2097152, False), True),
    ),
    'LIGHT/SUN': (
        ('angle', 'sun_angle', 'v', None, 0.009180432),
        ('shadow_cascade_max_distance', 'cascade_max_dist', 'v', None, 200.0),
        ('shadow_cascade_count', 'cascade_count', 'v', None, 4),
        ('shadow_cascade_exponent', 'cascade_exponent', 'v', None, 0.8),
        ('shadow_cascade_fade', 'cascade_fade', 'v', None, 0.1),
    ),
    'MATERIAL': (
        ('surface_render_method', 'surface_render_method', 'e', (0, {0: 'DITHERED', 1: 'BLENDED'}), 'DITHERED'),
        ('displacement_method', 'displacement_method', 'e', (0, {0: 'BUMP', 1: 'DISPLACEMENT', 2: 'BOTH'}), 'BUMP'),
        ('alpha_threshold', 'alpha_threshold', 'v', None, 0.5),
        ('use_transparency_overlap', 'blend_flag', 'b', (1, True), True),
        ('show_transparent_back', 'blend_flag', 'b', (1, True), True),
        ('use_backface_culling', 'blend_flag', 'b', (4, False), False),
        ('use_backface_culling_shadow', 'blend_flag', 'b', (32, False), False),
        ('use_backface_culling_lightprobe_volume', 'blend_flag', 'b', (16, True), True),
        ('use_transparent_shadow', 'blend_flag', 'b', (64, False), True),
        ('use_raytrace_refraction', 'blend_flag', 'b', (2, False), False),
        ('use_screen_refraction', 'blend_flag', 'b', (2, False), False),
        ('use_sss_translucency', 'blend_flag', 'b', (8, False), False),
        ('refraction_depth', 'refract_depth', 'v', None, 0.0),
        ('thickness_mode', 'thickness_mode', 'e', (0, {0: 'SPHERE', 1: 'SLAB'}), 'SPHERE'),
        ('use_thickness_from_shadow', 'blend_flag', 'b', (128, False), False),
        ('volume_intersection_method', 'volume_intersection_method', 'e', (0, {0: 'FAST', 1: 'ACCURATE'}), 'FAST'),
        ('max_vertex_displacement', 'inflate_bounds', 'v', None, 0.0),
        ('pass_index', 'index', 'v', None, 0),
        ('specular_color', 'specr+specg+specb', 'v', None, (1.0, 1.0, 1.0)),
        ('roughness', 'roughness', 'v', None, 0.4),
        ('specular_intensity', 'spec', 'v', None, 0.5),
        ('metallic', 'metallic', 'v', None, 0.0),
        ('line_color', 'line_col', 'v', None, (0.0, 0.0, 0.0, 0.0)),
        ('line_priority', 'line_priority', 'v', None, 0),
        ('shadow_method', 'blend_shadow', 'e', (0, {0: 'NONE', 1: 'OPAQUE', 2: 'CLIP', 3: 'HASHED'}), 'OPAQUE'),
        ('surface_render_method', 'blend_method', 'e', (0, {5: 'BLENDED'}), 'DITHERED'),
    ),
    'META': (
        ('update_method', 'flag', 'e', (0, {0: 'UPDATE_ALWAYS', 1: 'HALFRES', 2: 'FAST', 3: 'NEVER'}), 'UPDATE_ALWAYS'),
        ('resolution', 'wiresize', 'v', None, 0.4),
        ('render_resolution', 'rendersize', 'v', None, 0.2),
        ('threshold', 'thresh', 'v', None, 0.6),
        ('use_auto_texspace', 'texflag', 'b', (1, False), True),
    ),
    'METAELEMENT': (
        ('type', 'type', 'e', (0, {0: 'BALL', 4: 'CAPSULE', 5: 'PLANE', 6: 'ELLIPSOID', 7: 'CUBE'}), 'BALL'),
        ('rotation', 'quat', 'v', None, (1.0, 0.0, 0.0, 0.0)),
        ('radius', 'rad', 'v', None, 2.0),
        ('size_x', 'expx', 'v', None, 1.0),
        ('size_y', 'expy', 'v', None, 1.0),
        ('size_z', 'expz', 'v', None, 1.0),
        ('stiffness', 's', 'v', None, 2.0),
        ('use_negative', 'flag', 'b', (2, False), False),
        ('use_scale_stiffness', 'flag', 'b', (16, True), False),
        ('hide', 'flag', 'b', (8, False), False),
    ),
    'MOD/ARMATURE': (
        ('object', 'object', 'r', None, None),
        ('use_bone_envelopes', 'deformflag', 'b', (2, False), False),
        ('use_vertex_groups', 'deformflag', 'b', (1, False), True),
        ('use_deform_preserve_volume', 'deformflag', 'b', (4, False), False),
        ('use_multi_modifier', 'multi', 'b', (1, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'deformflag', 'b', (16, False), False),
    ),
    'MOD/ARRAY': (
        ('fit_type', 'fit_type', 'e', (0, {0: 'FIXED_COUNT', 1: 'FIT_LENGTH', 2: 'FIT_CURVE'}), 'FIXED_COUNT'),
        ('count', 'count', 'v', None, 2),
        ('fit_length', 'length', 'v', None, 0.0),
        ('curve', 'curve_ob', 'r', None, None),
        ('use_constant_offset', 'offset_type', 'b', (1, False), False),
        ('constant_offset_displace', 'offset', 'v', None, (1.0, 0.0, 0.0)),
        ('use_relative_offset', 'offset_type', 'b', (2, False), True),
        ('relative_offset_displace', 'scale', 'v', None, (1.0, 0.0, 0.0)),
        ('use_merge_vertices', 'flags', 'b', (1, False), False),
        ('use_merge_vertices_cap', 'flags', 'b', (2, False), False),
        ('merge_threshold', 'merge_dist', 'v', None, 0.01),
        ('use_object_offset', 'offset_type', 'b', (4, False), False),
        ('offset_object', 'offset_ob', 'r', None, None),
        ('start_cap', 'start_cap', 'r', None, None),
        ('end_cap', 'end_cap', 'r', None, None),
        ('offset_u', 'uv_offset.0', 'v', None, 0.0),
        ('offset_v', 'uv_offset.1', 'v', None, 0.0),
    ),
    'MOD/BEVEL': (
        ('width', 'value', 'v', None, 0.1),
        ('width_pct', 'value', 'v', None, 0.1),
        ('segments', 'res', 'v', None, 1),
        ('affect', 'affect_type', 'e', (0, {0: 'VERTICES', 1: 'EDGES'}), 'EDGES'),
        ('limit_method', 'lim_flags', 'e', (0, {0: 'NONE', 8: 'ANGLE', 16: 'WEIGHT', 32: 'VGROUP'}), 'ANGLE'),
        ('edge_weight', 'edge_weight_name', 's', None, 'bevel_weight_edge'),
        ('vertex_weight', 'vertex_weight_name', 's', None, 'bevel_weight_vert'),
        ('angle_limit', 'bevel_angle', 'v', None, 0.5235988),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flags', 'b', (4, False), False),
        ('use_clamp_overlap', 'flags', 'b', (8192, True), True),
        ('offset_type', 'val_flags', 'e', (0, {0: 'OFFSET', 1: 'WIDTH', 2: 'DEPTH', 3: 'PERCENT', 4: 'ABSOLUTE'}), 'OFFSET'),
        ('profile_type', 'profile_type', 'e', (0, {0: 'SUPERELLIPSE', 1: 'CUSTOM'}), 'SUPERELLIPSE'),
        ('profile', 'profile', 'v', None, 0.5),
        ('material', 'mat', 'v', None, -1),
        ('loop_slide', 'flags', 'b', (16384, True), True),
        ('mark_seam', 'edge_flags', 'b', (1, False), False),
        ('mark_sharp', 'edge_flags', 'b', (2, False), False),
        ('harden_normals', 'flags', 'b', (-32768, False), False),
        ('face_strength_mode', 'face_str_mode', 'e', (0, {0: 'FSTR_NONE', 1: 'FSTR_NEW', 2: 'FSTR_AFFECTED', 3: 'FSTR_ALL'}), 'FSTR_NONE'),
        ('miter_outer', 'miter_outer', 'e', (0, {0: 'MITER_SHARP', 1: 'MITER_PATCH', 2: 'MITER_ARC'}), 'MITER_SHARP'),
        ('miter_inner', 'miter_inner', 'e', (0, {0: 'MITER_SHARP', 2: 'MITER_ARC'}), 'MITER_SHARP'),
        ('spread', 'spread', 'v', None, 0.1),
        ('vmesh_method', 'vmesh_method', 'e', (0, {0: 'ADJ', 1: 'CUTOFF'}), 'ADJ'),
    ),
    'MOD/BOOLEAN': (
        ('object', 'object', 'r', None, None),
        ('collection', 'collection', 'r', None, None),
        ('operation', 'operation', 'e', (0, {0: 'INTERSECT', 1: 'UNION', 2: 'DIFFERENCE'}), 'DIFFERENCE'),
        ('operand_type', 'flag', 'e', (6, {2: 'OBJECT', 4: 'COLLECTION'}), 'OBJECT'),
        ('double_threshold', 'double_threshold', 'v', None, 1e-06),
        ('solver', 'solver', 'e', (0, {0: ('FLOAT', 'FAST'), 1: 'EXACT', 2: 'MANIFOLD'}), 'EXACT'),
        ('use_self', 'flag', 'b', (1, False), False),
        ('use_hole_tolerant', 'flag', 'b', (8, False), False),
        ('material_mode', 'material_mode', 'e', (0, {0: 'INDEX', 1: 'TRANSFER'}), 'INDEX'),
        ('debug_options', 'bm_flag', 'E', {1: 'SEPARATE', 2: 'NO_DISSOLVE', 4: 'NO_CONNECT_REGIONS'}, ()),
    ),
    'MOD/BUILD': (
        ('frame_start', 'start', 'v', None, 1.0),
        ('frame_duration', 'length', 'v', None, 100.0),
        ('use_reverse', 'flag', 'b', (2, False), False),
        ('use_random_order', 'flag', 'b', (1, False), False),
        ('seed', 'seed', 'v', None, 0),
    ),
    'MOD/CAST': (
        ('cast_type', 'type', 'e', (0, {0: 'SPHERE', 1: 'CYLINDER', 2: 'CUBOID'}), 'SPHERE'),
        ('object', 'object', 'r', None, None),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('use_x', 'flag', 'b', (2, False), True),
        ('use_y', 'flag', 'b', (4, False), True),
        ('use_z', 'flag', 'b', (8, False), True),
        ('use_radius_as_size', 'flag', 'b', (32, False), True),
        ('use_transform', 'flag', 'b', (16, False), False),
        ('factor', 'fac', 'v', None, 0.5),
        ('radius', 'radius', 'v', None, 0.0),
        ('size', 'size', 'v', None, 0.0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
    ),
    'MOD/CLOTH': (
        ('settings.goal_min', 'sim_parms.mingoal', 'v', None, 0.0),
        ('settings.goal_max', 'sim_parms.maxgoal', 'v', None, 1.0),
        ('settings.goal_default', 'sim_parms.defgoal', 'v', None, 0.0),
        ('settings.goal_spring', 'sim_parms.goalspring', 'v', None, 1.0),
        ('settings.goal_friction', 'sim_parms.goalfrict', 'v', None, 0.0),
        ('settings.internal_friction', 'sim_parms.velocity_smooth', 'v', None, 0.0),
        ('settings.collider_friction', 'sim_parms.collider_friction', 'v', None, 0.0),
        ('settings.density_target', 'sim_parms.density_target', 'v', None, 0.0),
        ('settings.density_strength', 'sim_parms.density_strength', 'v', None, 0.0),
        ('settings.mass', 'sim_parms.mass', 'v', None, 0.3),
        ('settings.vertex_group_mass', 'sim_parms.vgroup_mass', 'g', None, ''),
        ('settings.gravity', 'sim_parms.gravity', 'v', None, (0.0, 0.0, -9.81)),
        ('settings.air_damping', 'sim_parms.Cvi', 'v', None, 1.0),
        ('settings.pin_stiffness', 'sim_parms.goalspring', 'v', None, 1.0),
        ('settings.quality', 'sim_parms.stepsPerFrame', 'v', None, 5),
        ('settings.time_scale', 'sim_parms.time_scale', 'v', None, 1.0),
        ('settings.vertex_group_shrink', 'sim_parms.vgroup_shrink', 'g', None, ''),
        ('settings.shrink_min', 'sim_parms.shrink_max', 'v', None, 0.0),
        ('settings.shrink_max', 'sim_parms.shrink_max', 'v', None, 0.0),
        ('settings.voxel_cell_size', 'sim_parms.voxel_cell_size', 'v', None, 0.1),
        ('settings.tension_damping', 'sim_parms.tension_damp', 'v', None, 5.0),
        ('settings.compression_damping', 'sim_parms.compression_damp', 'v', None, 5.0),
        ('settings.shear_damping', 'sim_parms.shear_damp', 'v', None, 5.0),
        ('settings.tension_stiffness', 'sim_parms.max_tension', 'v', None, 15.0),
        ('settings.tension_stiffness_max', 'sim_parms.max_tension', 'v', None, 15.0),
        ('settings.compression_stiffness', 'sim_parms.compression', 'v', None, 15.0),
        ('settings.compression_stiffness_max', 'sim_parms.max_compression', 'v', None, 15.0),
        ('settings.shear_stiffness', 'sim_parms.max_shear', 'v', None, 5.0),
        ('settings.shear_stiffness_max', 'sim_parms.max_shear', 'v', None, 5.0),
        ('settings.sewing_force_max', 'sim_parms.max_sewing', 'v', None, 0.0),
        ('settings.vertex_group_structural_stiffness', 'sim_parms.vgroup_struct', 'g', None, ''),
        ('settings.vertex_group_shear_stiffness', 'sim_parms.vgroup_shear', 'g', None, ''),
        ('settings.bending_stiffness', 'sim_parms.bending', 'v', None, 0.5),
        ('settings.bending_stiffness_max', 'sim_parms.max_bend', 'v', None, 0.5),
        ('settings.bending_damping', 'sim_parms.bending_damping', 'v', None, 0.5),
        ('settings.use_sewing_springs', 'sim_parms.flags', 'b', (16384, False), False),
        ('settings.vertex_group_bending', 'sim_parms.vgroup_bend', 'g', None, ''),
        ('settings.use_dynamic_mesh', 'sim_parms.flags', 'b', (32768, False), False),
        ('settings.bending_model', 'sim_parms.bending_model', 'e', (0, {0: 'LINEAR', 1: 'ANGULAR'}), 'ANGULAR'),
        ('settings.use_internal_springs', 'sim_parms.flags', 'b', (128, False), False),
        ('settings.internal_spring_normal_check', 'sim_parms.flags', 'b', (512, False), True),
        ('settings.internal_spring_max_length', 'sim_parms.internal_spring_max_length', 'v', None, 0.0),
        ('settings.internal_spring_max_diversion', 'sim_parms.internal_spring_max_diversion', 'v', None, 0.7853982),
        ('settings.internal_tension_stiffness', 'sim_parms.internal_tension', 'v', None, 15.0),
        ('settings.internal_tension_stiffness_max', 'sim_parms.max_internal_tension', 'v', None, 15.0),
        ('settings.internal_compression_stiffness', 'sim_parms.internal_compression', 'v', None, 15.0),
        ('settings.internal_compression_stiffness_max', 'sim_parms.max_internal_compression', 'v', None, 15.0),
        ('settings.vertex_group_intern', 'sim_parms.vgroup_intern', 'g', None, ''),
        ('settings.use_pressure', 'sim_parms.flags', 'b', (32, False), False),
        ('settings.use_pressure_volume', 'sim_parms.flags', 'b', (64, False), False),
        ('settings.uniform_pressure_force', 'sim_parms.uniform_pressure_force', 'v', None, 0.0),
        ('settings.target_volume', 'sim_parms.target_volume', 'v', None, 0.0),
        ('settings.pressure_factor', 'sim_parms.pressure_factor', 'v', None, 1.0),
        ('settings.fluid_density', 'sim_parms.fluid_density', 'v', None, 0.0),
        ('settings.vertex_group_pressure', 'sim_parms.vgroup_pressure', 'g', None, ''),
        ('collision_settings.use_collision', 'coll_parms.flags', 'b', (2, False), True),
        ('collision_settings.distance_min', 'coll_parms.epsilon', 'v', None, 0.015),
        ('collision_settings.friction', 'coll_parms.friction', 'v', None, 5.0),
        ('collision_settings.damping', 'coll_parms.damping', 'v', None, 0.0),
        ('collision_settings.collision_quality', 'coll_parms.loop_count', 'v', None, 2),
        ('collision_settings.impulse_clamp', 'coll_parms.clamp', 'v', None, 0.0),
        ('collision_settings.use_self_collision', 'coll_parms.flags', 'b', (4, False), False),
        ('collision_settings.self_distance_min', 'coll_parms.selfepsilon', 'v', None, 0.015),
        ('collision_settings.self_friction', 'coll_parms.self_friction', 'v', None, 5.0),
        ('collision_settings.collection', 'coll_parms.group', 'r', None, None),
        ('collision_settings.vertex_group_self_collisions', 'coll_parms.vgroup_selfcol', 'g', None, ''),
        ('collision_settings.vertex_group_object_collisions', 'coll_parms.vgroup_objcol', 'g', None, ''),
        ('collision_settings.self_impulse_clamp', 'coll_parms.self_clamp', 'v', None, 0.0),
        ('settings.effector_weights.apply_to_hair_growing', 'sim_parms.effector_weights.flag', 'b', (1, False), False),
        ('settings.effector_weights.collection', 'sim_parms.effector_weights.group', 'r', None, None),
        ('settings.effector_weights.gravity', 'sim_parms.effector_weights.global_gravity', 'v', None, 1.0),
        ('settings.effector_weights.all', 'sim_parms.effector_weights.weight.0', 'v', None, 1.0),
        ('settings.effector_weights.force', 'sim_parms.effector_weights.weight.1', 'v', None, 1.0),
        ('settings.effector_weights.vortex', 'sim_parms.effector_weights.weight.2', 'v', None, 1.0),
        ('settings.effector_weights.magnetic', 'sim_parms.effector_weights.weight.3', 'v', None, 1.0),
        ('settings.effector_weights.wind', 'sim_parms.effector_weights.weight.4', 'v', None, 1.0),
        ('settings.effector_weights.curve_guide', 'sim_parms.effector_weights.weight.5', 'v', None, 1.0),
        ('settings.effector_weights.texture', 'sim_parms.effector_weights.weight.6', 'v', None, 1.0),
        ('settings.effector_weights.harmonic', 'sim_parms.effector_weights.weight.7', 'v', None, 1.0),
        ('settings.effector_weights.charge', 'sim_parms.effector_weights.weight.8', 'v', None, 1.0),
        ('settings.effector_weights.lennardjones', 'sim_parms.effector_weights.weight.9', 'v', None, 1.0),
        ('settings.effector_weights.boid', 'sim_parms.effector_weights.weight.10', 'v', None, 1.0),
        ('settings.effector_weights.turbulence', 'sim_parms.effector_weights.weight.11', 'v', None, 1.0),
        ('settings.effector_weights.drag', 'sim_parms.effector_weights.weight.12', 'v', None, 1.0),
        ('settings.effector_weights.smokeflow', 'sim_parms.effector_weights.weight.13', 'v', None, 1.0),
    ),
    'MOD/CORRECTIVE_SMOOTH': (
        ('factor', 'lambda_', 'v', None, 0.5),
        ('iterations', 'repeat', 'v', None, 5),
        ('scale', 'scale', 'v', None, 1.0),
        ('rest_source', 'rest_source', 'e', (0, {0: 'ORCO', 1: 'BIND'}), 'ORCO'),
        ('smooth_type', 'smooth_type', 'e', (0, {0: 'SIMPLE', 1: 'LENGTH_WEIGHTED'}), 'SIMPLE'),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('use_only_smooth', 'flag', 'b', (2, False), False),
        ('use_pin_boundary', 'flag', 'b', (4, False), False),
    ),
    'MOD/CURVE': (
        ('object', 'object', 'r', None, None),
        ('vertex_group', 'name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('deform_axis', 'defaxis', 'e', (0, {1: 'POS_X', 2: 'POS_Y', 3: 'POS_Z', 4: 'NEG_X', 5: 'NEG_Y', 6: 'NEG_Z'}), 'POS_X'),
    ),
    'MOD/DATA_TRANSFER': (
        ('object', 'ob_source', 'r', None, None),
        ('use_object_transform', 'flags', 'b', (1, False), True),
        ('use_vert_data', 'flags', 'b', (268435456, False), False),
        ('use_edge_data', 'flags', 'b', (536870912, False), False),
        ('use_loop_data', 'flags', 'b', (1073741824, False), False),
        ('use_poly_data', 'flags', 'b', (-2147483648, False), False),
        ('data_types_verts', 'data_types', 'E', {1: 'VGROUP_WEIGHTS', 8: 'BEVEL_WEIGHT_VERT', 134283264: 'COLOR_VERTEX'}, ()),
        ('data_types_edges', 'data_types', 'E', {256: 'SHARP_EDGE', 512: 'SEAM', 1024: 'CREASE', 2048: 'BEVEL_WEIGHT_EDGE', 4096: 'FREESTYLE_EDGE'}, ()),
        ('data_types_loops', 'data_types', 'E', {131072: 'CUSTOM_NORMAL', 16777216: 'UV', 805306368: 'COLOR_CORNER'}, ()),
        ('data_types_polys', 'data_types', 'E', {33554432: 'SMOOTH', 67108864: 'FREESTYLE_FACE'}, ()),
        ('vert_mapping', 'vmap_mode', 'e', (234882992, {272: 'NEAREST', 288: 'EDGE_NEAREST', 384: 'POLY_NEAREST', 1312: 'EDGEINTERP_NEAREST', 1408: 'POLYINTERP_NEAREST', 1664: 'POLYINTERP_VNORPROJ', 234881024: 'TOPOLOGY'}), 'NEAREST'),
        ('edge_mapping', 'emap_mode', 'e', (218105776, {272: 'VERT_NEAREST', 288: 'NEAREST', 384: 'POLY_NEAREST', 1552: 'EDGEINTERP_VNORPROJ', 218103808: 'TOPOLOGY'}), 'NEAREST'),
        ('loop_mapping', 'lmap_mode', 'e', (184553424, {384: 'NEAREST_POLY', 1408: 'POLYINTERP_NEAREST', 1664: 'POLYINTERP_LNORPROJ', 2384: 'NEAREST_NORMAL', 2448: 'NEAREST_POLYNOR', 184549376: 'TOPOLOGY'}), 'NEAREST_POLYNOR'),
        ('poly_mapping', 'pmap_mode', 'e', (117444480, {384: 'NEAREST', 1664: 'POLYINTERP_PNORPROJ', 2176: 'NORMAL', 117440512: 'TOPOLOGY'}), 'NEAREST'),
        ('use_max_distance', 'flags', 'b', (2, False), False),
        ('max_distance', 'map_max_distance', 'v', None, 1.0),
        ('ray_radius', 'map_ray_radius', 'v', None, 0.0),
        ('islands_precision', 'islands_precision', 'v', None, 0.0),
        ('layers_vgroup_select_dst', 'layers_select_dst.0', 'e', (3, {1: 'INDEX', 2: 'NAME'}), 'NAME'),
        ('layers_vcol_vert_select_dst', 'layers_select_dst.4', 'e', (3, {1: 'INDEX', 2: 'NAME'}), 'NAME'),
        ('layers_vcol_loop_select_dst', 'layers_select_dst.2', 'e', (3, {1: 'INDEX', 2: 'NAME'}), 'NAME'),
        ('layers_uv_select_dst', 'layers_select_dst.3', 'e', (3, {1: 'INDEX', 2: 'NAME'}), 'NAME'),
        ('mix_factor', 'mix_factor', 'v', None, 1.0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flags', 'b', (4, False), False),
        ('mix_mode', 'mix_mode', 'e', (0, {0: 'REPLACE', 1: 'ABOVE_THRESHOLD', 2: 'BELOW_THRESHOLD', 16: 'MIX', 17: 'ADD', 18: 'SUB', 19: 'MUL'}), 'REPLACE'),
    ),
    'MOD/DECIMATE': (
        ('decimate_type', 'mode', 'e', (0, {0: 'COLLAPSE', 1: 'UNSUBDIV', 2: 'DISSOLVE'}), 'COLLAPSE'),
        ('ratio', 'percent', 'v', None, 1.0),
        ('iterations', 'iter', 'v', None, 0),
        ('angle_limit', 'angle', 'v', None, 0.08726646),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('use_collapse_triangulate', 'flag', 'b', (2, False), False),
        ('use_symmetry', 'flag', 'b', (8, False), False),
        ('symmetry_axis', 'symmetry_axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('vertex_group_factor', 'defgrp_factor', 'v', None, 1.0),
        ('use_dissolve_boundaries', 'flag', 'b', (4, False), False),
        ('delimit', 'delimit', 'E', {1: 'NORMAL', 2: 'MATERIAL', 4: 'SEAM', 8: 'SHARP', 16: 'UV'}, ()),
    ),
    'MOD/DISPLACE': (
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('mid_level', 'midlevel', 'v', None, 0.5),
        ('strength', 'strength', 'v', None, 1.0),
        ('direction', 'direction', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z', 3: 'NORMAL', 4: 'RGB_TO_XYZ', 5: 'CUSTOM_NORMAL'}), 'NORMAL'),
        ('space', 'space', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL'}), 'LOCAL'),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('texture', 'texture', 'r', None, None),
        ('texture_coords', 'texmapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('uv_layer', 'uvlayer_name', 's', None, ''),
        ('texture_coords_object', 'map_object', 'r', None, None),
        ('texture_coords_bone', 'map_bone', 's', None, ''),
    ),
    'MOD/EDGE_SPLIT': (
        ('split_angle', 'split_angle', 'v', None, 0.5235988),
        ('use_edge_angle', 'flags', 'b', (2, False), True),
        ('use_edge_sharp', 'flags', 'b', (4, False), True),
    ),
    'MOD/EXPLODE': (
        ('vertex_group', 'vgroup', 'g', None, ''),
        ('protect', 'protect', 'v', None, 0.0),
        ('use_edge_cut', 'flag', 'b', (4, False), False),
        ('show_unborn', 'flag', 'b', (8, False), True),
        ('show_alive', 'flag', 'b', (16, False), True),
        ('show_dead', 'flag', 'b', (32, False), True),
        ('use_size', 'flag', 'b', (2, False), False),
        ('particle_uv', 'uvname', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (64, False), False),
    ),
    'MOD/GREASE_PENCIL_ARMATURE': (
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('object', 'object', 'r', None, None),
        ('use_bone_envelopes', 'deformflag', 'b', (2, False), False),
        ('use_vertex_groups', 'deformflag', 'b', (1, False), True),
        ('use_deform_preserve_volume', 'deformflag', 'b', (4, False), False),
    ),
    'MOD/GREASE_PENCIL_ARRAY': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_constant_offset_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_relative_offset_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('open_object_offset_panel', 'modifier.layout_panel_open_flag', 'b', (4, False), False),
        ('open_randomize_panel', 'modifier.layout_panel_open_flag', 'b', (8, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (16, False), False),
        ('count', 'count', 'v', None, 2),
        ('offset_object', 'object', 'r', None, None),
        ('constant_offset', 'offset', 'v', None, (0.0, 0.0, 0.0)),
        ('relative_offset', 'shift', 'v', None, (1.0, 0.0, 0.0)),
        ('random_offset', 'rnd_offset', 'v', None, (0.0, 0.0, 0.0)),
        ('random_rotation', 'rnd_rot', 'v', None, (0.0, 0.0, 0.0)),
        ('random_scale', 'rnd_scale', 'v', None, (0.0, 0.0, 0.0)),
        ('seed', 'seed', 'v', None, 1),
        ('replace_material', 'mat_rpl', 'v', None, 0),
        ('use_constant_offset', 'flag', 'b', (128, False), False),
        ('use_object_offset', 'flag', 'b', (512, False), False),
        ('use_relative_offset', 'flag', 'b', (256, False), True),
        ('use_uniform_random_scale', 'flag', 'b', (1024, False), False),
    ),
    'MOD/GREASE_PENCIL_BUILD': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_frame_range_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('open_fading_panel', 'modifier.layout_panel_open_flag', 'b', (4, False), False),
        ('mode', 'mode', 'e', (0, {0: 'SEQUENTIAL', 1: 'CONCURRENT', 2: 'ADDITIVE'}), 'SEQUENTIAL'),
        ('transition', 'transition', 'e', (0, {0: 'GROW', 1: 'SHRINK', 2: 'FADE'}), 'GROW'),
        ('start_delay', 'start_delay', 'v', None, 0.0),
        ('length', 'length', 'v', None, 100.0),
        ('concurrent_time_alignment', 'time_alignment', 'e', (0, {0: 'START', 1: 'END'}), 'START'),
        ('time_mode', 'time_mode', 'e', (3, {0: 'FRAMES', 1: 'PERCENTAGE', 2: 'DRAWSPEED'}), 'FRAMES'),
        ('speed_factor', 'speed_fac', 'v', None, 1.2),
        ('speed_maxgap', 'speed_maxgap', 'v', None, 0.5),
        ('use_restrict_frame_range', 'flag', 'b', (1, False), False),
        ('use_percentage', 'time_mode', 'b', (1, False), False),
        ('percentage_factor', 'percentage_fac', 'v', None, 0.0),
        ('frame_start', 'start_frame', 'v', None, 1.0),
        ('frame_end', 'end_frame', 'v', None, 125.0),
        ('use_fading', 'flag', 'b', (16384, False), False),
        ('fade_factor', 'fade_fac', 'v', None, 0.0),
        ('target_vertex_group', 'target_vgname', 's', None, ''),
        ('fade_opacity_strength', 'fade_opacity_strength', 'v', None, 0.0),
        ('fade_thickness_strength', 'fade_thickness_strength', 'v', None, 0.0),
        ('object', 'object', 'r', None, None),
    ),
    'MOD/GREASE_PENCIL_COLOR': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('color_mode', 'color_mode', 'e', (0, {0: 'STROKE', 1: 'FILL', 2: 'BOTH'}), 'BOTH'),
        ('hue', 'hsv.0', 'v', None, 0.5),
        ('saturation', 'hsv.1', 'v', None, 1.0),
        ('value', 'hsv.2', 'v', None, 1.0),
    ),
    'MOD/GREASE_PENCIL_DASH': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('segment_active_index', 'segment_active_index', 'v', None, 0),
        ('dash_offset', 'dash_offset', 'v', None, 0),
    ),
    'MOD/GREASE_PENCIL_ENVELOPE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('mode', 'mode', 'e', (0, {0: 'DEFORM', 1: 'SEGMENTS', 2: 'FILLS'}), 'SEGMENTS'),
        ('spread', 'spread', 'v', None, 10),
        ('mat_nr', 'mat_nr', 'v', None, -1),
        ('thickness', 'thickness', 'v', None, 1.0),
        ('strength', 'strength', 'v', None, 1.0),
        ('skip', 'skip', 'v', None, 0),
    ),
    'MOD/GREASE_PENCIL_HOOK': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_falloff_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('object', 'object', 'r', None, None),
        ('subtarget', 'subtarget', 's', None, ''),
        ('strength', 'force', 'v', None, 0.5),
        ('falloff_type', 'falloff_type', 'e', (0, {0: 'NONE', 1: 'CURVE', 2: 'SHARP', 3: 'SMOOTH', 4: 'ROOT', 5: 'LINEAR', 6: 'CONSTANT', 7: 'SPHERE', 8: 'INVERSE_SQUARE'}), 'SMOOTH'),
        ('falloff_radius', 'falloff', 'v', None, 0.0),
        ('center', 'cent', 'v', None, (0.0, 0.0, 0.0)),
        ('use_falloff_uniform', 'flag', 'b', (1, False), False),
    ),
    'MOD/GREASE_PENCIL_LATTICE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('object', 'object', 'r', None, None),
        ('strength', 'strength', 'v', None, 1.0),
    ),
    'MOD/GREASE_PENCIL_LENGTH': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_random_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_curvature_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (4, False), False),
        ('start_factor', 'start_fac', 'v', None, 0.1),
        ('end_factor', 'end_fac', 'v', None, 0.1),
        ('start_length', 'start_fac', 'v', None, 0.1),
        ('end_length', 'end_fac', 'v', None, 0.1),
        ('random_start_factor', 'rand_start_fac', 'v', None, 0.0),
        ('random_end_factor', 'rand_end_fac', 'v', None, 0.0),
        ('random_offset', 'rand_offset', 'v', None, 0.0),
        ('use_random', 'flag', 'b', (64, False), False),
        ('seed', 'seed', 'v', None, 0),
        ('step', 'step', 'v', None, 4),
        ('overshoot_factor', 'overshoot_fac', 'v', None, 0.1),
        ('mode', 'mode', 'e', (0, {0: 'RELATIVE', 1: 'ABSOLUTE'}), 'RELATIVE'),
        ('use_curvature', 'flag', 'b', (16, False), True),
        ('invert_curvature', 'flag', 'b', (32, False), False),
        ('point_density', 'point_density', 'v', None, 30.0),
        ('segment_influence', 'segment_influence', 'v', None, 0.0),
        ('max_angle', 'max_angle', 'v', None, 2.96706),
    ),
    'MOD/GREASE_PENCIL_MIRROR': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('object', 'object', 'r', None, None),
        ('use_axis_x', 'flag', 'b', (1, False), True),
        ('use_axis_y', 'flag', 'b', (2, False), False),
        ('use_axis_z', 'flag', 'b', (4, False), False),
    ),
    'MOD/GREASE_PENCIL_MULTIPLY': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_fading_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('use_fade', 'flag', 'b', (4, False), False),
        ('duplicates', 'duplications', 'v', None, 3),
        ('distance', 'distance', 'v', None, 0.1),
        ('offset', 'offset', 'v', None, 0.0),
        ('fading_thickness', 'fading_thickness', 'v', None, 0.5),
        ('fading_opacity', 'fading_opacity', 'v', None, 0.5),
        ('fading_center', 'fading_center', 'v', None, 0.5),
    ),
    'MOD/GREASE_PENCIL_NOISE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_random_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('factor', 'factor', 'v', None, 0.5),
        ('factor_strength', 'factor_strength', 'v', None, 0.0),
        ('factor_thickness', 'factor_thickness', 'v', None, 0.0),
        ('factor_uvs', 'factor_uvs', 'v', None, 0.0),
        ('use_random', 'flag', 'b', (1, False), True),
        ('seed', 'seed', 'v', None, 1),
        ('noise_scale', 'noise_scale', 'v', None, 0.0),
        ('noise_offset', 'noise_offset', 'v', None, 0.0),
        ('step', 'step', 'v', None, 4),
        ('random_mode', 'noise_mode', 'e', (0, {0: 'STEP', 1: 'KEYFRAME'}), 'STEP'),
    ),
    'MOD/GREASE_PENCIL_OFFSET': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_general_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('offset_mode', 'offset_mode', 'e', (0, {0: 'RANDOM', 1: 'LAYER', 2: 'MATERIAL', 3: 'STROKE'}), 'RANDOM'),
        ('location', 'loc', 'v', None, (0.0, 0.0, 0.0)),
        ('rotation', 'rot', 'v', None, (0.0, 0.0, 0.0)),
        ('scale', 'scale', 'v', None, (0.0, 0.0, 0.0)),
        ('stroke_location', 'stroke_loc', 'v', None, (0.0, 0.0, 0.0)),
        ('stroke_rotation', 'stroke_rot', 'v', None, (0.0, 0.0, 0.0)),
        ('stroke_scale', 'stroke_scale', 'v', None, (0.0, 0.0, 0.0)),
        ('seed', 'seed', 'v', None, 0),
        ('stroke_step', 'stroke_step', 'v', None, 1),
        ('stroke_start_offset', 'stroke_start_offset', 'v', None, 0),
        ('use_uniform_random_scale', 'flag', 'b', (1, False), False),
    ),
    'MOD/GREASE_PENCIL_OPACITY': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('color_mode', 'color_mode', 'e', (0, {0: 'STROKE', 1: 'FILL', 2: 'BOTH', 3: 'HARDNESS'}), 'BOTH'),
        ('color_factor', 'color_factor', 'v', None, 1.0),
        ('hardness_factor', 'hardness_factor', 'v', None, 1.0),
        ('use_weight_as_factor', 'flag', 'b', (1, False), False),
        ('use_uniform_opacity', 'flag', 'b', (2, False), False),
    ),
    'MOD/GREASE_PENCIL_OUTLINE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('thickness', 'thickness', 'v', None, 1),
        ('sample_length', 'sample_length', 'v', None, 0.0),
        ('subdivision', 'subdiv', 'v', None, 3),
        ('use_keep_shape', 'flag', 'b', (1, False), True),
        ('object', 'object', 'r', None, None),
    ),
    'MOD/GREASE_PENCIL_SHRINKWRAP': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('wrap_method', 'shrink_type', 'e', (0, {0: 'NEAREST_SURFACEPOINT', 1: 'PROJECT', 2: 'NEAREST_VERTEX', 3: 'TARGET_PROJECT'}), 'NEAREST_SURFACEPOINT'),
        ('wrap_mode', 'shrink_mode', 'e', (0, {0: 'ON_SURFACE', 1: 'INSIDE', 2: 'OUTSIDE', 3: 'OUTSIDE_SURFACE', 4: 'ABOVE_SURFACE'}), 'ON_SURFACE'),
        ('cull_face', 'shrink_opts', 'e', (24, {0: 'OFF', 8: 'FRONT', 16: 'BACK'}), 'OFF'),
        ('target', 'target', 'r', None, None),
        ('auxiliary_target', 'aux_target', 'r', None, None),
        ('offset', 'keep_dist', 'v', None, 0.05),
        ('project_limit', 'proj_limit', 'v', None, 0.0),
        ('use_project_x', 'proj_axis', 'b', (1, False), False),
        ('use_project_y', 'proj_axis', 'b', (2, False), False),
        ('use_project_z', 'proj_axis', 'b', (4, False), False),
        ('subsurf_levels', 'subsurf_levels', 'v', None, 0),
        ('use_negative_direction', 'shrink_opts', 'b', (2, False), False),
        ('use_positive_direction', 'shrink_opts', 'b', (1, False), True),
        ('use_invert_cull', 'shrink_opts', 'b', (128, False), False),
        ('smooth_factor', 'smooth_factor', 'v', None, 0.05),
        ('smooth_step', 'smooth_step', 'v', None, 1),
    ),
    'MOD/GREASE_PENCIL_SIMPLIFY': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('factor', 'factor', 'v', None, 0.0),
        ('mode', 'mode', 'e', (0, {0: 'FIXED', 1: 'ADAPTIVE', 2: 'SAMPLE', 3: 'MERGE'}), 'FIXED'),
        ('step', 'step', 'v', None, 1),
        ('length', 'length', 'v', None, 0.1),
        ('sharp_threshold', 'sharp_threshold', 'v', None, 0.0),
        ('distance', 'distance', 'v', None, 0.1),
    ),
    'MOD/GREASE_PENCIL_SMOOTH': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('factor', 'factor', 'v', None, 1.0),
        ('use_edit_position', 'flag', 'b', (1, False), True),
        ('use_edit_strength', 'flag', 'b', (2, False), False),
        ('use_edit_thickness', 'flag', 'b', (4, False), False),
        ('use_edit_uv', 'flag', 'b', (8, False), False),
        ('step', 'step', 'v', None, 1),
        ('use_keep_shape', 'flag', 'b', (16, False), False),
        ('use_smooth_ends', 'flag', 'b', (32, False), False),
    ),
    'MOD/GREASE_PENCIL_SUBDIV': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('level', 'level', 'v', None, 1),
        ('subdivision_type', 'type', 'e', (0, {0: 'CATMULL_CLARK', 1: 'SIMPLE'}), 'CATMULL_CLARK'),
    ),
    'MOD/GREASE_PENCIL_TEXTURE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('uv_offset', 'uv_offset', 'v', None, 0.0),
        ('uv_scale', 'uv_scale', 'v', None, 1.0),
        ('alignment_rotation', 'alignment_rotation', 'v', None, 0.0),
        ('fill_rotation', 'fill_rotation', 'v', None, 0.0),
        ('fill_offset', 'fill_offset', 'v', None, (0.0, 0.0)),
        ('fill_scale', 'fill_scale', 'v', None, 1.0),
        ('fit_method', 'fit_method', 'e', (0, {0: 'FIT_STROKE', 1: 'CONSTANT_LENGTH'}), 'CONSTANT_LENGTH'),
        ('mode', 'mode', 'e', (0, {0: 'STROKE', 1: 'FILL', 2: 'STROKE_AND_FILL'}), 'STROKE'),
    ),
    'MOD/GREASE_PENCIL_THICKNESS': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('thickness', 'thickness', 'v', None, 0.02),
        ('thickness_factor', 'thickness_fac', 'v', None, 1.0),
        ('use_weight_factor', 'flag', 'b', (2, False), False),
        ('use_uniform_thickness', 'flag', 'b', (1, False), False),
    ),
    'MOD/GREASE_PENCIL_TIME': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_custom_range_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
        ('segment_active_index', 'segment_active_index', 'v', None, 0),
        ('mode', 'mode', 'e', (0, {0: 'NORMAL', 1: 'REVERSE', 2: 'FIX', 3: 'PINGPONG', 4: 'CHAIN'}), 'NORMAL'),
        ('offset', 'offset', 'v', None, 1),
        ('frame_scale', 'frame_scale', 'v', None, 1.0),
        ('frame_start', 'sfra', 'v', None, 1),
        ('frame_end', 'efra', 'v', None, 250),
        ('use_keep_loop', 'flag', 'b', (1, False), True),
        ('use_custom_frame_range', 'flag', 'b', (2, False), False),
    ),
    'MOD/GREASE_PENCIL_TINT': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('use_custom_curve', 'influence.flag', 'b', (128, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('color_mode', 'color_mode', 'e', (0, {0: 'STROKE', 1: 'FILL', 2: 'BOTH'}), 'BOTH'),
        ('factor', 'factor', 'v', None, 0.5),
        ('tint_mode', 'tint_mode', 'e', (0, {0: 'UNIFORM', 1: 'GRADIENT'}), 'UNIFORM'),
        ('color', 'color', 'v', None, (1.0, 1.0, 1.0)),
        ('object', 'object', 'r', None, None),
        ('radius', 'radius', 'v', None, 1.0),
        ('use_weight_as_factor', 'flag', 'b', (1, False), False),
    ),
    'MOD/GREASE_PENCIL_VERTEX_WEIGHT_ANGLE': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('target_vertex_group', 'target_vgname', 's', None, ''),
        ('use_multiply', 'flag', 'b', (32, False), False),
        ('use_invert_output', 'flag', 'b', (64, False), False),
        ('angle', 'angle', 'v', None, 0.0),
        ('axis', 'axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Y'),
        ('space', 'space', 'e', (0, {0: 'LOCAL', 1: 'WORLD'}), 'LOCAL'),
        ('minimum_weight', 'min_weight', 'v', None, 0.0),
    ),
    'MOD/GREASE_PENCIL_VERTEX_WEIGHT_PROXIMITY': (
        ('tree_node_filter', 'influence.layer_name', 's', None, ''),
        ('use_layer_pass_filter', 'influence.flag', 'b', (2, False), False),
        ('layer_pass_filter', 'influence.layer_pass', 'v', None, 0),
        ('invert_layer_filter', 'influence.flag', 'b', (1, False), False),
        ('invert_layer_pass_filter', 'influence.flag', 'b', (4, False), False),
        ('use_layer_group_filter', 'influence.flag', 'b', (256, False), False),
        ('use_material_pass_filter', 'influence.flag', 'b', (16, False), False),
        ('material_pass_filter', 'influence.material_pass', 'v', None, 0),
        ('invert_material_filter', 'influence.flag', 'b', (8, False), False),
        ('invert_material_pass_filter', 'influence.flag', 'b', (32, False), False),
        ('vertex_group_name', 'influence.vertex_group_name', 's', None, ''),
        ('invert_vertex_group', 'influence.flag', 'b', (64, False), False),
        ('open_influence_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('use_multiply', 'flag', 'b', (2, False), False),
        ('use_invert_output', 'flag', 'b', (1, False), False),
        ('target_vertex_group', 'target_vgname', 's', None, ''),
        ('object', 'object', 'r', None, None),
        ('distance_start', 'dist_start', 'v', None, 0.0),
        ('minimum_weight', 'min_weight', 'v', None, 0.0),
        ('distance_end', 'dist_end', 'v', None, 20.0),
    ),
    'MOD/HOOK': (
        ('strength', 'force', 'v', None, 1.0),
        ('falloff_type', 'falloff_type', 'e', (0, {0: 'NONE', 1: 'CURVE', 2: 'SHARP', 3: 'SMOOTH', 4: 'ROOT', 5: 'LINEAR', 6: 'CONSTANT', 7: 'SPHERE', 8: 'INVERSE_SQUARE'}), 'SMOOTH'),
        ('falloff_radius', 'falloff', 'v', None, 0.0),
        ('center', 'cent', 'v', None, (0.0, 0.0, 0.0)),
        ('object', 'object', 'r', None, None),
        ('subtarget', 'subtarget', 's', None, ''),
        ('use_falloff_uniform', 'flag', 'b', (1, False), False),
        ('vertex_group', 'name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (2, False), False),
    ),
    'MOD/LAPLACIANDEFORM': (
        ('vertex_group', 'anchor_grp_name', 's', None, ''),
        ('iterations', 'repeat', 'v', None, 1),
        ('invert_vertex_group', 'flag', 'b', (2, False), False),
    ),
    'MOD/LAPLACIANSMOOTH': (
        ('use_x', 'flag', 'b', (2, False), True),
        ('use_y', 'flag', 'b', (4, False), True),
        ('use_z', 'flag', 'b', (8, False), True),
        ('use_volume_preserve', 'flag', 'b', (16, False), True),
        ('use_normalized', 'flag', 'b', (32, False), True),
        ('lambda_factor', 'lambda_', 'v', None, 0.01),
        ('lambda_border', 'lambda_border', 'v', None, 0.01),
        ('iterations', 'repeat', 'v', None, 1),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (64, False), False),
    ),
    'MOD/LATTICE': (
        ('object', 'object', 'r', None, None),
        ('vertex_group', 'name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('strength', 'strength', 'v', None, 1.0),
    ),
    'MOD/MASK': (
        ('mode', 'mode', 'e', (0, {0: 'VERTEX_GROUP', 1: 'ARMATURE'}), 'VERTEX_GROUP'),
        ('armature', 'ob_arm', 'r', None, None),
        ('vertex_group', 'vgroup', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('use_smooth', 'flag', 'b', (2, False), False),
        ('threshold', 'threshold', 'v', None, 0.0),
    ),
    'MOD/MESH_CACHE': (
        ('cache_format', 'type', 'e', (0, {1: 'MDD', 2: 'PC2'}), 'MDD'),
        ('interpolation', 'interp', 'e', (0, {0: 'NONE', 1: 'LINEAR'}), 'LINEAR'),
        ('time_mode', 'time_mode', 'e', (0, {0: 'FRAME', 1: 'TIME', 2: 'FACTOR'}), 'FRAME'),
        ('play_mode', 'play_mode', 'e', (0, {0: 'SCENE', 1: 'CUSTOM'}), 'SCENE'),
        ('deform_mode', 'deform_mode', 'e', (0, {0: 'OVERWRITE', 1: 'INTEGRATE'}), 'OVERWRITE'),
        ('factor', 'factor', 'v', None, 1.0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('forward_axis', 'forward_axis', 'e', (0, {0: 'POS_X', 1: 'POS_Y', 2: 'POS_Z', 3: 'NEG_X', 4: 'NEG_Y', 5: 'NEG_Z'}), 'POS_Y'),
        ('up_axis', 'up_axis', 'e', (0, {0: 'POS_X', 1: 'POS_Y', 2: 'POS_Z', 3: 'NEG_X', 4: 'NEG_Y', 5: 'NEG_Z'}), 'POS_Z'),
        ('flip_axis', 'flip_axis', 'B', ((1, 2, 4), False), None),
        ('frame_start', 'frame_start', 'v', None, 0.0),
        ('frame_scale', 'frame_scale', 'v', None, 1.0),
        ('eval_frame', 'eval_frame', 'v', None, 0.0),
        ('eval_time', 'eval_time', 'v', None, 0.0),
        ('eval_factor', 'eval_factor', 'v', None, 0.0),
        ('filepath', 'filepath', 's', None, ''),
    ),
    'MOD/MESH_DEFORM': (
        ('object', 'object', 'r', None, None),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('precision', 'gridsize', 'v', None, 5),
        ('use_dynamic_bind', 'flag', 'b', (2, False), False),
    ),
    'MOD/MESH_SEQUENCE_CACHE': (
        ('object_path', 'object_path', 's', None, ''),
        ('read_data', 'read_flag', 'E', {1: 'VERT', 2: 'POLY', 4: 'UV', 8: 'COLOR', 32: 'ATTRIBUTES'}, None),
        ('use_vertex_interpolation', 'read_flag', 'b', (16, False), None),
        ('velocity_scale', 'velocity_scale', 'v', None, 1.0),
    ),
    'MOD/MESH_TO_VOLUME': (
        ('object', 'object', 'r', None, None),
        ('resolution_mode', 'resolution_mode', 'e', (0, {0: 'VOXEL_AMOUNT', 1: 'VOXEL_SIZE'}), 'VOXEL_AMOUNT'),
        ('voxel_size', 'voxel_size', 'v', None, 0.1),
        ('voxel_amount', 'voxel_amount', 'v', None, 32),
        ('interior_band_width', 'interior_band_width', 'v', None, 0.2),
        ('density', 'density', 'v', None, 1.0),
    ),
    'MOD/MIRROR': (
        ('use_axis', 'flag', 'B', ((8, 16, 32), False), (True, False, False)),
        ('use_bisect_axis', 'flag', 'B', ((256, 512, 1024), False), (False, False, False)),
        ('use_bisect_flip_axis', 'flag', 'B', ((2048, 4096, 8192), False), (False, False, False)),
        ('use_clip', 'flag', 'b', (1, False), False),
        ('use_mirror_vertex_groups', 'flag', 'b', (64, False), True),
        ('use_mirror_merge', 'flag', 'b', (128, True), True),
        ('use_mirror_u', 'flag', 'b', (2, False), False),
        ('use_mirror_v', 'flag', 'b', (4, False), False),
        ('use_mirror_udim', 'flag', 'b', (16384, False), False),
        ('mirror_offset_u', 'uv_offset.0', 'v', None, 0.0),
        ('mirror_offset_v', 'uv_offset.1', 'v', None, 0.0),
        ('offset_u', 'uv_offset_copy.0', 'v', None, 0.0),
        ('offset_v', 'uv_offset_copy.1', 'v', None, 0.0),
        ('merge_threshold', 'tolerance', 'v', None, 0.001),
        ('bisect_threshold', 'bisect_threshold', 'v', None, 0.001),
        ('mirror_object', 'mirror_ob', 'r', None, None),
    ),
    'MOD/MULTIRES': (
        ('uv_smooth', 'uv_smooth', 'e', (0, {0: 'NONE', 1: 'PRESERVE_CORNERS', 2: 'PRESERVE_CORNERS_AND_JUNCTIONS', 3: 'PRESERVE_CORNERS_JUNCTIONS_AND_CONCAVE', 4: 'PRESERVE_BOUNDARIES', 5: 'SMOOTH_ALL'}), 'PRESERVE_BOUNDARIES'),
        ('quality', 'quality', 'v', None, 4),
        ('boundary_smooth', 'boundary_smooth', 'e', (0, {0: 'ALL', 1: 'PRESERVE_CORNERS'}), 'ALL'),
        ('show_only_control_edges', 'flags', 'b', (1, False), True),
        ('use_creases', 'flags', 'b', (4, False), True),
        ('use_custom_normals', 'flags', 'b', (8, False), False),
        ('use_sculpt_base_mesh', 'flags', 'b', (16, False), False),
    ),
    'MOD/NORMAL_EDIT': (
        ('mode', 'mode', 'e', (0, {0: 'RADIAL', 1: 'DIRECTIONAL'}), 'RADIAL'),
        ('offset', 'offset', 'v', None, (0.0, 0.0, 0.0)),
        ('mix_mode', 'mix_mode', 'e', (0, {0: 'COPY', 1: 'ADD', 2: 'SUB', 3: 'MUL'}), 'COPY'),
        ('mix_factor', 'mix_factor', 'v', None, 1.0),
        ('mix_limit', 'mix_limit', 'v', None, 3.141593),
        ('no_polynors_fix', 'flag', 'b', (4, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('target', 'target', 'r', None, None),
        ('use_direction_parallel', 'flag', 'b', (2, False), False),
    ),
    'MOD/OCEAN': (
        ('geometry_mode', 'geometry_mode', 'e', (0, {0: 'GENERATE', 1: 'DISPLACE'}), 'GENERATE'),
        ('size', 'size', 'v', None, 1.0),
        ('repeat_x', 'repeat_x', 'v', None, 1),
        ('repeat_y', 'repeat_y', 'v', None, 1),
        ('use_normals', 'flag', 'b', (2, False), False),
        ('use_foam', 'flag', 'b', (1, False), False),
        ('use_spray', 'flag', 'b', (4, False), False),
        ('invert_spray', 'flag', 'b', (8, False), False),
        ('spray_layer_name', 'spraylayername', 's', None, ''),
        ('resolution', 'resolution', 'v', None, 7),
        ('viewport_resolution', 'viewport_resolution', 'v', None, 7),
        ('spatial_size', 'spatial_size', 'v', None, 50),
        ('wind_velocity', 'wind_velocity', 'v', None, 30.0),
        ('damping', 'damp', 'v', None, 0.5),
        ('wave_scale_min', 'smallest_wave', 'v', None, 0.01),
        ('wave_alignment', 'wave_alignment', 'v', None, 0.0),
        ('wave_direction', 'wave_direction', 'v', None, 0.0),
        ('wave_scale', 'wave_scale', 'v', None, 1.0),
        ('depth', 'depth', 'v', None, 200.0),
        ('foam_coverage', 'foam_coverage', 'v', None, 0.0),
        ('bake_foam_fade', 'foam_fade', 'v', None, 0.98),
        ('foam_layer_name', 'foamlayername', 's', None, ''),
        ('choppiness', 'chop_amount', 'v', None, 1.0),
        ('time', 'time', 'v', None, 1.0),
        ('spectrum', 'spectrum', 'e', (0, {0: 'PHILLIPS', 1: 'PIERSON_MOSKOWITZ', 2: 'JONSWAP', 3: 'TEXEL_MARSEN_ARSLOE'}), 'PHILLIPS'),
        ('fetch_jonswap', 'fetch_jonswap', 'v', None, 120.0),
        ('sharpen_peak_jonswap', 'sharpen_peak_jonswap', 'v', None, 0.0),
        ('random_seed', 'seed', 'v', None, 0),
        ('frame_start', 'bakestart', 'v', None, 1),
        ('frame_end', 'bakeend', 'v', None, 250),
        ('filepath', 'cachepath', 's', None, None),
    ),
    'MOD/PARTICLE_INSTANCE': (
        ('object', 'ob', 'r', None, None),
        ('particle_system_index', 'psys', 'v', None, 1),
        ('axis', 'axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('space', 'space', 'e', (0, {0: 'WORLD', 1: 'LOCAL'}), 'WORLD'),
        ('use_normal', 'flag', 'b', (1, False), True),
        ('use_children', 'flag', 'b', (2, False), False),
        ('use_path', 'flag', 'b', (4, False), False),
        ('show_unborn', 'flag', 'b', (8, False), True),
        ('show_alive', 'flag', 'b', (16, False), True),
        ('show_dead', 'flag', 'b', (32, False), True),
        ('use_preserve_shape', 'flag', 'b', (64, False), False),
        ('use_size', 'flag', 'b', (128, False), False),
        ('position', 'position', 'v', None, 1.0),
        ('random_position', 'random_position', 'v', None, 0.0),
        ('rotation', 'rotation', 'v', None, 0.0),
        ('random_rotation', 'random_rotation', 'v', None, 0.0),
        ('particle_amount', 'particle_amount', 'v', None, 1.0),
        ('particle_offset', 'particle_offset', 'v', None, 0.0),
        ('index_layer_name', 'index_layer_name', 's', None, ''),
        ('value_layer_name', 'value_layer_name', 's', None, ''),
    ),
    'MOD/REMESH': (
        ('mode', 'mode', 'e', (0, {0: 'BLOCKS', 1: 'SMOOTH', 2: 'SHARP', 3: 'VOXEL'}), 'VOXEL'),
        ('scale', 'scale', 'v', None, 0.9),
        ('threshold', 'threshold', 'v', None, 1.0),
        ('octree_depth', 'depth', 'v', None, 4),
        ('sharpness', 'hermite_num', 'v', None, 1.0),
        ('voxel_size', 'voxel_size', 'v', None, 0.1),
        ('adaptivity', 'adaptivity', 'v', None, 0.0),
        ('use_remove_disconnected', 'flag', 'b', (1, False), True),
        ('use_smooth_shade', 'flag', 'b', (2, False), False),
    ),
    'MOD/SCREW': (
        ('object', 'ob_axis', 'r', None, None),
        ('steps', 'steps', 'v', None, 16),
        ('render_steps', 'render_steps', 'v', None, 16),
        ('iterations', 'iter', 'v', None, 1),
        ('axis', 'axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('angle', 'angle', 'v', None, 6.283185),
        ('screw_offset', 'screw_ofs', 'v', None, 0.0),
        ('merge_threshold', 'merge_dist', 'v', None, 0.01),
        ('use_normal_flip', 'flag', 'b', (1, False), False),
        ('use_normal_calculate', 'flag', 'b', (2, False), False),
        ('use_object_screw_offset', 'flag', 'b', (4, False), False),
        ('use_merge_vertices', 'flag', 'b', (256, False), False),
        ('use_smooth_shade', 'flag', 'b', (32, False), True),
        ('use_stretch_u', 'flag', 'b', (64, False), False),
        ('use_stretch_v', 'flag', 'b', (128, False), False),
    ),
    'MOD/SHRINKWRAP': (
        ('wrap_method', 'shrinkType', 'e', (0, {0: 'NEAREST_SURFACEPOINT', 1: 'PROJECT', 2: 'NEAREST_VERTEX', 3: 'TARGET_PROJECT'}), 'NEAREST_SURFACEPOINT'),
        ('wrap_mode', 'shrinkMode', 'e', (0, {0: 'ON_SURFACE', 1: 'INSIDE', 2: 'OUTSIDE', 3: 'OUTSIDE_SURFACE', 4: 'ABOVE_SURFACE'}), 'ON_SURFACE'),
        ('cull_face', 'shrinkOpts', 'e', (24, {0: 'OFF', 8: 'FRONT', 16: 'BACK'}), 'OFF'),
        ('target', 'target', 'r', None, None),
        ('auxiliary_target', 'auxTarget', 'r', None, None),
        ('vertex_group', 'vgroup_name', 's', None, ''),
        ('offset', 'keepDist', 'v', None, 0.0),
        ('project_limit', 'projLimit', 'v', None, 0.0),
        ('use_project_x', 'projAxis', 'b', (1, False), False),
        ('use_project_y', 'projAxis', 'b', (2, False), False),
        ('use_project_z', 'projAxis', 'b', (4, False), False),
        ('subsurf_levels', 'subsurfLevels', 'v', None, 0),
        ('use_negative_direction', 'shrinkOpts', 'b', (2, False), False),
        ('use_positive_direction', 'shrinkOpts', 'b', (1, False), True),
        ('use_invert_cull', 'shrinkOpts', 'b', (128, False), False),
        ('invert_vertex_group', 'shrinkOpts', 'b', (64, False), False),
    ),
    'MOD/SIMPLE_DEFORM': (
        ('deform_method', 'mode', 'e', (0, {1: 'TWIST', 2: 'BEND', 3: 'TAPER', 4: 'STRETCH'}), 'TWIST'),
        ('vertex_group', 'vgroup_name', 's', None, ''),
        ('deform_axis', 'deform_axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('origin', 'origin', 'r', None, None),
        ('factor', 'factor', 'v', None, 0.7853982),
        ('angle', 'factor', 'v', None, 0.7853982),
        ('limits', 'limit', 'v', None, (0.0, 1.0)),
        ('lock_x', 'axis', 'b', (1, False), False),
        ('lock_y', 'axis', 'b', (2, False), False),
        ('lock_z', 'axis', 'b', (4, False), False),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
    ),
    'MOD/SKIN': (
        ('branch_smoothing', 'branch_smoothing', 'v', None, 0.0),
        ('use_smooth_shade', 'flag', 'b', (1, False), False),
        ('use_x_symmetry', 'symmetry_axes', 'b', (1, False), True),
        ('use_y_symmetry', 'symmetry_axes', 'b', (2, False), False),
        ('use_z_symmetry', 'symmetry_axes', 'b', (4, False), False),
    ),
    'MOD/SMOOTH': (
        ('use_x', 'flag', 'b', (2, False), True),
        ('use_y', 'flag', 'b', (4, False), True),
        ('use_z', 'flag', 'b', (8, False), True),
        ('factor', 'fac', 'v', None, 0.5),
        ('iterations', 'repeat', 'v', None, 1),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
    ),
    'MOD/SOLIDIFY': (
        ('solidify_mode', 'mode', 'e', (0, {0: 'EXTRUDE', 1: 'NON_MANIFOLD'}), 'EXTRUDE'),
        ('thickness', 'offset', 'v', None, 0.01),
        ('thickness_clamp', 'offset_clamp', 'v', None, 0.0),
        ('use_thickness_angle_clamp', 'flag', 'b', (128, False), False),
        ('thickness_vertex_group', 'offset_fac_vg', 'v', None, 0.0),
        ('offset', 'offset_fac', 'v', None, -1.0),
        ('edge_crease_inner', 'crease_inner', 'v', None, 0.0),
        ('edge_crease_outer', 'crease_outer', 'v', None, 0.0),
        ('edge_crease_rim', 'crease_rim', 'v', None, 0.0),
        ('material_offset', 'mat_ofs', 'v', None, 0),
        ('material_offset_rim', 'mat_ofs_rim', 'v', None, 0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('shell_vertex_group', 'shell_defgrp_name', 's', None, ''),
        ('rim_vertex_group', 'rim_defgrp_name', 's', None, ''),
        ('use_rim', 'flag', 'b', (1, False), True),
        ('use_even_offset', 'flag', 'b', (2, False), False),
        ('use_quality_normals', 'flag', 'b', (4, False), False),
        ('invert_vertex_group', 'flag', 'b', (8, False), False),
        ('use_flat_faces', 'flag', 'b', (256, False), False),
        ('use_flip_normals', 'flag', 'b', (32, False), False),
        ('use_rim_only', 'flag', 'b', (64, False), False),
        ('nonmanifold_thickness_mode', 'nonmanifold_offset_mode', 'e', (0, {0: 'FIXED', 1: 'EVEN', 2: 'CONSTRAINTS'}), 'CONSTRAINTS'),
        ('nonmanifold_boundary_mode', 'nonmanifold_boundary_mode', 'e', (0, {0: 'NONE', 1: 'ROUND', 2: 'FLAT'}), 'NONE'),
        ('nonmanifold_merge_threshold', 'merge_tolerance', 'v', None, 0.0001),
        ('bevel_convex', 'bevel_convex', 'v', None, 0.0),
    ),
    'MOD/SUBSURF': (
        ('uv_smooth', 'uv_smooth', 'e', (0, {0: 'NONE', 1: 'PRESERVE_CORNERS', 2: 'PRESERVE_CORNERS_AND_JUNCTIONS', 3: 'PRESERVE_CORNERS_JUNCTIONS_AND_CONCAVE', 4: 'PRESERVE_BOUNDARIES', 5: 'SMOOTH_ALL'}), 'PRESERVE_BOUNDARIES'),
        ('quality', 'quality', 'v', None, 3),
        ('boundary_smooth', 'boundary_smooth', 'e', (0, {0: 'ALL', 1: 'PRESERVE_CORNERS'}), 'ALL'),
        ('subdivision_type', 'subdivType', 'e', (0, {0: 'CATMULL_CLARK', 1: 'SIMPLE'}), 'CATMULL_CLARK'),
        ('levels', 'levels', 'v', None, 1),
        ('render_levels', 'renderLevels', 'v', None, 2),
        ('show_only_control_edges', 'flags', 'b', (4, False), True),
        ('use_creases', 'flags', 'b', (16, False), True),
        ('use_custom_normals', 'flags', 'b', (32, False), False),
        ('use_limit_surface', 'flags', 'b', (64, True), True),
        ('use_adaptive_subdivision', 'flags', 'b', (128, False), False),
        ('adaptive_space', 'adaptive_space', 'e', (0, {0: 'PIXEL', 1: 'OBJECT'}), 'PIXEL'),
        ('adaptive_pixel_size', 'adaptive_pixel_size', 'v', None, 1.0),
        ('adaptive_object_edge_length', 'adaptive_object_edge_length', 'v', None, 0.01),
        ('open_adaptive_subdivision_panel', 'modifier.layout_panel_open_flag', 'b', (1, False), False),
        ('open_advanced_panel', 'modifier.layout_panel_open_flag', 'b', (2, False), False),
    ),
    'MOD/SURFACE_DEFORM': (
        ('target', 'target', 'r', None, None),
        ('falloff', 'falloff', 'v', None, 4.0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flags', 'b', (2, False), False),
        ('use_sparse_bind', 'flags', 'b', (4, False), False),
        ('strength', 'strength', 'v', None, 1.0),
    ),
    'MOD/TRIANGULATE': (
        ('quad_method', 'quad_method', 'e', (0, {0: 'BEAUTY', 1: 'FIXED', 2: 'FIXED_ALTERNATE', 3: 'SHORTEST_DIAGONAL', 4: 'LONGEST_DIAGONAL'}), 'SHORTEST_DIAGONAL'),
        ('ngon_method', 'ngon_method', 'e', (0, {0: 'BEAUTY', 1: 'CLIP'}), 'BEAUTY'),
        ('min_vertices', 'min_vertices', 'v', None, 4),
        ('keep_custom_normals', 'flag', 'b', (2, False), False),
    ),
    'MOD/UV_PROJECT': (
        ('uv_layer', 'uvlayer_name', 's', None, ''),
        ('projector_count', 'num_projectors', 'v', None, 1),
        ('aspect_x', 'aspectx', 'v', None, 1.0),
        ('aspect_y', 'aspecty', 'v', None, 1.0),
        ('scale_x', 'scalex', 'v', None, 1.0),
        ('scale_y', 'scaley', 'v', None, 1.0),
    ),
    'MOD/UV_WARP': (
        ('axis_u', 'axis_u', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('axis_v', 'axis_v', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Y'),
        ('center', 'center', 'v', None, (0.5, 0.5)),
        ('offset', 'offset', 'v', None, (0.0, 0.0)),
        ('scale', 'scale', 'v', None, (1.0, 1.0)),
        ('rotation', 'rotation', 'v', None, 0.0),
        ('object_from', 'object_src', 'r', None, None),
        ('bone_from', 'bone_src', 's', None, ''),
        ('object_to', 'object_dst', 'r', None, None),
        ('bone_to', 'bone_dst', 's', None, ''),
        ('vertex_group', 'vgroup_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('uv_layer', 'uvlayer_name', 's', None, ''),
    ),
    'MOD/VERTEX_WEIGHT_EDIT': (
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('falloff_type', 'falloff_type', 'e', (0, {0: 'LINEAR', 1: 'CURVE', 2: 'SHARP', 3: 'SMOOTH', 4: 'ROOT', 7: 'ICON_SPHERECURVE', 8: 'RANDOM', 9: 'STEP'}), 'LINEAR'),
        ('invert_falloff', 'edit_flags', 'b', (2, False), False),
        ('normalize', 'edit_flags', 'b', (1, False), False),
        ('use_add', 'edit_flags', 'b', (8, False), False),
        ('use_remove', 'edit_flags', 'b', (16, False), False),
        ('default_weight', 'default_weight', 'v', None, 0.0),
        ('add_threshold', 'add_threshold', 'v', None, 0.01),
        ('remove_threshold', 'rem_threshold', 'v', None, 0.01),
        ('mask_constant', 'mask_constant', 'v', None, 1.0),
        ('mask_vertex_group', 'mask_defgrp_name', 's', None, ''),
        ('invert_mask_vertex_group', 'edit_flags', 'b', (4, False), False),
        ('mask_texture', 'mask_texture', 'r', None, None),
        ('mask_tex_use_channel', 'mask_tex_use_channel', 'e', (0, {1: 'INT', 2: 'RED', 3: 'GREEN', 4: 'BLUE', 5: 'HUE', 6: 'SAT', 7: 'VAL', 8: 'ALPHA'}), 'INT'),
        ('mask_tex_mapping', 'mask_tex_mapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('mask_tex_uv_layer', 'mask_tex_uvlayer_name', 's', None, ''),
        ('mask_tex_map_object', 'mask_tex_map_obj', 'r', None, None),
        ('mask_tex_map_bone', 'mask_tex_map_bone', 's', None, ''),
    ),
    'MOD/VERTEX_WEIGHT_MIX': (
        ('vertex_group_a', 'defgrp_name_a', 's', None, ''),
        ('vertex_group_b', 'defgrp_name_b', 's', None, ''),
        ('invert_vertex_group_a', 'flag', 'b', (4, False), False),
        ('invert_vertex_group_b', 'flag', 'b', (8, False), False),
        ('default_weight_a', 'default_weight_a', 'v', None, 0.0),
        ('default_weight_b', 'default_weight_b', 'v', None, 0.0),
        ('mix_mode', 'mix_mode', 'e', (0, {1: 'SET', 2: 'ADD', 3: 'SUB', 4: 'MUL', 5: 'DIV', 6: 'DIF', 7: 'AVG', 8: 'MIN', 9: 'MAX'}), 'SET'),
        ('mix_set', 'mix_set', 'e', (0, {1: 'ALL', 2: 'A', 3: 'B', 4: 'OR', 5: 'AND'}), 'AND'),
        ('normalize', 'flag', 'b', (2, False), False),
        ('mask_constant', 'mask_constant', 'v', None, 1.0),
        ('mask_vertex_group', 'mask_defgrp_name', 's', None, ''),
        ('invert_mask_vertex_group', 'flag', 'b', (1, False), False),
        ('mask_texture', 'mask_texture', 'r', None, None),
        ('mask_tex_use_channel', 'mask_tex_use_channel', 'e', (0, {1: 'INT', 2: 'RED', 3: 'GREEN', 4: 'BLUE', 5: 'HUE', 6: 'SAT', 7: 'VAL', 8: 'ALPHA'}), 'INT'),
        ('mask_tex_mapping', 'mask_tex_mapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('mask_tex_uv_layer', 'mask_tex_uvlayer_name', 's', None, ''),
        ('mask_tex_map_object', 'mask_tex_map_obj', 'r', None, None),
        ('mask_tex_map_bone', 'mask_tex_map_bone', 's', None, ''),
    ),
    'MOD/VERTEX_WEIGHT_PROXIMITY': (
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('proximity_mode', 'proximity_mode', 'e', (0, {1: 'OBJECT', 2: 'GEOMETRY'}), 'OBJECT'),
        ('proximity_geometry', 'proximity_flags', 'E', {1: 'VERTEX', 2: 'EDGE', 4: 'FACE'}, ('VERTEX',)),
        ('target', 'proximity_ob_target', 'r', None, None),
        ('min_dist', 'min_dist', 'v', None, 0.0),
        ('max_dist', 'max_dist', 'v', None, 1.0),
        ('falloff_type', 'falloff_type', 'e', (0, {0: 'LINEAR', 1: 'CURVE', 2: 'SHARP', 3: 'SMOOTH', 4: 'ROOT', 7: 'ICON_SPHERECURVE', 8: 'RANDOM', 9: 'STEP'}), 'LINEAR'),
        ('invert_falloff', 'proximity_flags', 'b', (16, False), False),
        ('normalize', 'proximity_flags', 'b', (32, False), False),
        ('mask_constant', 'mask_constant', 'v', None, 1.0),
        ('mask_vertex_group', 'mask_defgrp_name', 's', None, ''),
        ('invert_mask_vertex_group', 'proximity_flags', 'b', (8, False), False),
        ('mask_texture', 'mask_texture', 'r', None, None),
        ('mask_tex_use_channel', 'mask_tex_use_channel', 'e', (0, {1: 'INT', 2: 'RED', 3: 'GREEN', 4: 'BLUE', 5: 'HUE', 6: 'SAT', 7: 'VAL', 8: 'ALPHA'}), 'INT'),
        ('mask_tex_mapping', 'mask_tex_mapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('mask_tex_uv_layer', 'mask_tex_uvlayer_name', 's', None, ''),
        ('mask_tex_map_object', 'mask_tex_map_obj', 'r', None, None),
        ('mask_tex_map_bone', 'mask_tex_map_bone', 's', None, ''),
    ),
    'MOD/VOLUME_DISPLACE': (
        ('strength', 'strength', 'v', None, 0.5),
        ('texture', 'texture', 'r', None, None),
        ('texture_map_mode', 'texture_map_mode', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT'}), 'LOCAL'),
        ('texture_map_object', 'texture_map_object', 'r', None, None),
        ('texture_mid_level', 'texture_mid_level', 'v', None, (0.5, 0.5, 0.5)),
        ('texture_sample_radius', 'texture_sample_radius', 'v', None, 1.0),
    ),
    'MOD/VOLUME_TO_MESH': (
        ('object', 'object', 'r', None, None),
        ('threshold', 'threshold', 'v', None, 0.1),
        ('adaptivity', 'adaptivity', 'v', None, 0.0),
        ('use_smooth_shade', 'flag', 'b', (1, False), False),
        ('grid_name', 'grid_name', 's', None, 'density'),
        ('resolution_mode', 'resolution_mode', 'e', (0, {0: 'GRID', 1: 'VOXEL_AMOUNT', 2: 'VOXEL_SIZE'}), 'GRID'),
        ('voxel_size', 'voxel_size', 'v', None, 0.1),
        ('voxel_amount', 'voxel_amount', 'v', None, 32),
    ),
    'MOD/WARP': (
        ('object_from', 'object_from', 'r', None, None),
        ('bone_from', 'bone_from', 's', None, ''),
        ('object_to', 'object_to', 'r', None, None),
        ('bone_to', 'bone_to', 's', None, ''),
        ('strength', 'strength', 'v', None, 1.0),
        ('falloff_type', 'falloff_type', 'e', (0, {0: 'NONE', 1: 'CURVE', 2: 'SHARP', 3: 'SMOOTH', 4: 'ROOT', 5: 'LINEAR', 6: 'CONSTANT', 7: 'SPHERE', 8: 'INVERSE_SQUARE'}), 'SMOOTH'),
        ('falloff_radius', 'falloff_radius', 'v', None, 1.0),
        ('use_volume_preserve', 'flag', 'b', (1, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (2, False), False),
        ('texture', 'texture', 'r', None, None),
        ('texture_coords', 'texmapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('uv_layer', 'uvlayer_name', 's', None, ''),
        ('texture_coords_object', 'map_object', 'r', None, None),
        ('texture_coords_bone', 'map_bone', 's', None, ''),
    ),
    'MOD/WAVE': (
        ('use_x', 'flag', 'b', (2, False), True),
        ('use_y', 'flag', 'b', (4, False), True),
        ('use_cyclic', 'flag', 'b', (8, False), True),
        ('use_normal', 'flag', 'b', (16, False), False),
        ('use_normal_x', 'flag', 'b', (32, False), True),
        ('use_normal_y', 'flag', 'b', (64, False), True),
        ('use_normal_z', 'flag', 'b', (128, False), True),
        ('time_offset', 'timeoffs', 'v', None, 0.0),
        ('lifetime', 'lifetime', 'v', None, 0.0),
        ('damping_time', 'damp', 'v', None, 10.0),
        ('falloff_radius', 'falloff', 'v', None, 0.0),
        ('start_position_x', 'startx', 'v', None, 0.0),
        ('start_position_y', 'starty', 'v', None, 0.0),
        ('start_position_object', 'objectcenter', 'r', None, None),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('speed', 'speed', 'v', None, 0.25),
        ('height', 'height', 'v', None, 0.5),
        ('width', 'width', 'v', None, 1.5),
        ('narrowness', 'narrow', 'v', None, 1.5),
        ('texture', 'texture', 'r', None, None),
        ('texture_coords', 'texmapping', 'e', (0, {0: 'LOCAL', 1: 'GLOBAL', 2: 'OBJECT', 3: 'UV'}), 'LOCAL'),
        ('uv_layer', 'uvlayer_name', 's', None, ''),
        ('texture_coords_object', 'map_object', 'r', None, None),
        ('texture_coords_bone', 'map_bone', 's', None, ''),
    ),
    'MOD/WEIGHTED_NORMAL': (
        ('weight', 'weight', 'v', None, 50),
        ('mode', 'mode', 'e', (0, {0: 'FACE_AREA', 1: 'CORNER_ANGLE', 2: 'FACE_AREA_WITH_ANGLE'}), 'FACE_AREA'),
        ('thresh', 'thresh', 'v', None, 0.01),
        ('keep_sharp', 'flag', 'b', (1, False), False),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (2, False), False),
        ('use_face_influence', 'flag', 'b', (4, False), False),
    ),
    'MOD/WELD': (
        ('mode', 'mode', 'e', (0, {0: 'ALL', 1: 'CONNECTED'}), 'ALL'),
        ('merge_threshold', 'merge_dist', 'v', None, 0.001),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
        ('loose_edges', 'flag', 'b', (2, False), False),
    ),
    'MOD/WIREFRAME': (
        ('thickness', 'offset', 'v', None, 0.02),
        ('thickness_vertex_group', 'offset_fac_vg', 'v', None, 0.0),
        ('offset', 'offset_fac', 'v', None, 0.0),
        ('use_replace', 'flag', 'b', (2, False), True),
        ('use_boundary', 'flag', 'b', (4, False), False),
        ('use_even_offset', 'flag', 'b', (8, False), True),
        ('use_relative_offset', 'flag', 'b', (16, False), False),
        ('use_crease', 'flag', 'b', (32, False), False),
        ('crease_weight', 'crease_weight', 'v', None, 1.0),
        ('material_offset', 'mat_ofs', 'v', None, 0),
        ('vertex_group', 'defgrp_name', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (1, False), False),
    ),
    'MODBASE': (
        ('show_viewport', 'modifier.mode', 'b', (1, False), True),
        ('show_render', 'modifier.mode', 'b', (2, False), True),
        ('show_in_editmode', 'modifier.mode', 'b', (4, False), None),
        ('show_on_cage', 'modifier.mode', 'b', (8, False), False),
        ('use_apply_on_spline', 'modifier.mode', 'b', (64, False), False),
        ('use_pin_to_last', 'modifier.flag', 'b', (16, False), False),
    ),
    'NODE/*': (
        ('label', 'label', 's', None, ''),
        ('color', 'color', 'v', None, (0.608, 0.608, 0.608)),
        ('mute', 'flag', 'b', (512, False), False),
    ),
    'NODE/CompositorNodeAlphaOver@4': (
        ('use_premultiply', 'custom1', 'b', (1, False), False),
        ('premul', 'custom3', 'v', None, 0.0),
        ('premul', 'storage.x', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeAntiAliasing@4': (
        ('threshold', 'storage.threshold', 'v', None, None),
        ('contrast_limit', 'storage.contrast_limit', 'v', None, 0.2),
        ('corner_rounding', 'storage.corner_rounding', 'v', None, 0.25),
    ),
    'NODE/CompositorNodeBilateralblur@4': (
        ('iterations', 'storage.iter', 'O', 1, None),
        ('sigma_color', 'storage.sigma_color', 'v', None, 0.3),
        ('sigma_space', 'storage.sigma_space', 'v', None, 5.0),
    ),
    'NODE/CompositorNodeBlur@4': (
        ('use_variable_size', 'custom1', 'b', (1, False), False),
        ('use_extended_bounds', 'custom1', 'b', (2, False), False),
        ('size_x', 'storage.sizex', 'v', None, 0),
        ('size_y', 'storage.sizey', 'v', None, 0),
        ('use_relative', 'storage.relative', 'b', (1, False), False),
        ('aspect_correction', 'storage.aspect', 'e', (0, {0: 'NONE', 1: 'Y', 2: 'X'}), 'NONE'),
        ('factor', 'storage.fac', 'v', None, 0.0),
        ('factor_x', 'storage.percentx', 'v', None, 0.0),
        ('factor_y', 'storage.percenty', 'v', None, 0.0),
        ('filter_type', 'storage.filtertype', 'e', (0, {0: 'FLAT', 1: 'TENT', 2: 'QUAD', 3: 'CUBIC', 4: 'CATROM', 5: 'GAUSS', 6: 'MITCH', 7: 'FAST_GAUSS'}), 'GAUSS'),
        ('use_bokeh', 'storage.bokeh', 'b', (1, False), False),
        ('use_gamma_correction', 'storage.gamma', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeBokehBlur@4': (
        ('use_variable_size', 'custom1', 'b', (1, False), False),
        ('use_extended_bounds', 'custom1', 'b', (2, False), False),
        ('blur_max', 'custom4', 'v', None, None),
    ),
    'NODE/CompositorNodeBokehImage@4': (
        ('angle', 'storage.angle', 'v', None, 0.0),
        ('flaps', 'storage.flaps', 'v', None, 5),
        ('rounding', 'storage.rounding', 'v', None, 0.0),
        ('catadioptric', 'storage.catadioptric', 'v', None, 0.0),
        ('shift', 'storage.lensshift', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeBoxMask@4': (
        ('mask_type', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'NOT'}), 'ADD'),
        ('x', 'storage.x', 'v', None, 0.5),
        ('y', 'storage.y', 'v', None, 0.5),
        ('mask_width', 'storage.width', 'v', None, 0.2),
        ('mask_height', 'storage.height', 'v', None, 0.1),
        ('rotation', 'storage.rotation', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeBrightContrast@4': (
        ('use_premultiply', 'custom1', 'b', (1, False), None),
    ),
    'NODE/CompositorNodeChannelMatte@4': (
        ('color_space', 'custom1', 'e', (0, {1: 'RGB', 2: 'HSV', 3: 'YUV', 4: 'YCC'}), 'RGB'),
        ('matte_channel', 'custom2', 'e', (0, {1: 'R', 2: 'G', 3: 'B'}), 'G'),
        ('limit_method', 'storage.algorithm', 'e', (0, {0: 'SINGLE', 1: 'MAX'}), 'MAX'),
        ('limit_channel', 'storage.channel', 'e', (0, {1: 'R', 2: 'G', 3: 'B'}), 'R'),
        ('limit_max', 'storage.t1', 'v', None, 1.0),
        ('limit_min', 'storage.t2', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeChromaMatte@4': (
        ('tolerance', 'storage.t1', 'v', None, 0.5235988),
        ('threshold', 'storage.t2', 'v', None, 0.1745329),
        ('lift', 'custom4', 'v', None, 0.0),
        ('gain', 'storage.fstrength', 'v', None, 1.0),
        ('shadow_adjust', 'custom3', 'v', None, 0.0),
        ('lift', 'storage.fsize', 'v', None, 0.0),
        ('shadow_adjust', 'storage.t3', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeColorBalance@4': (
        ('correction_method', 'custom1', 'e', (0, {0: 'LIFT_GAMMA_GAIN', 1: 'OFFSET_POWER_SLOPE', 2: 'WHITEPOINT'}), 'LIFT_GAMMA_GAIN'),
        ('lift', 'storage.lift', 'v', None, (1.0, 1.0, 1.0)),
        ('gamma', 'storage.gamma', 'v', None, (1.0, 1.0, 1.0)),
        ('gain', 'storage.gain', 'v', None, (1.0, 1.0, 1.0)),
        ('offset', 'storage.offset', 'v', None, (0.0, 0.0, 0.0)),
        ('power', 'storage.power', 'v', None, (1.0, 1.0, 1.0)),
        ('slope', 'storage.slope', 'v', None, (1.0, 1.0, 1.0)),
        ('offset_basis', 'storage.offset_basis', 'v', None, 0.0),
        ('input_temperature', 'storage.input_temperature', 'v', None, 6500.0),
        ('input_tint', 'storage.input_tint', 'v', None, 10.0),
        ('output_temperature', 'storage.output_temperature', 'v', None, 6500.0),
        ('output_tint', 'storage.output_tint', 'v', None, 10.0),
        ('slope', 'storage.gain', 'v', None, (1.0, 1.0, 1.0)),
    ),
    'NODE/CompositorNodeColorCorrection@4': (
        ('red', 'custom1', 'b', (1, False), True),
        ('green', 'custom1', 'b', (2, False), True),
        ('blue', 'custom1', 'b', (4, False), True),
        ('master_saturation', 'storage.data.val', 'S', -9.862233e-10, 1.0),
        ('master_contrast', 'storage.data.val', 'S', -8.707429e-10, 1.0),
        ('master_gamma', 'storage.data.val', 'S', -9.939627e-10, 1.0),
        ('master_gain', 'storage.master.gain', 'v', None, 1.0),
        ('master_lift', 'storage.master.lift', 'v', None, 0.0),
        ('shadows_lift', 'storage.shadows.lift', 'v', None, 0.0),
        ('midtones_saturation', 'storage.midtones.saturation', 'v', None, 1.0),
        ('midtones_contrast', 'storage.midtones.contrast', 'v', None, 1.0),
        ('midtones_gamma', 'storage.midtones.gamma', 'v', None, 1.0),
        ('midtones_gain', 'storage.midtones.gain', 'v', None, 1.0),
        ('midtones_lift', 'storage.midtones.lift', 'v', None, 0.0),
        ('highlights_saturation', 'storage.highlights.saturation', 'v', None, 1.0),
        ('highlights_contrast', 'storage.highlights.contrast', 'v', None, 1.0),
        ('highlights_gamma', 'storage.highlights.gamma', 'v', None, 1.0),
        ('highlights_gain', 'storage.highlights.gain', 'v', None, 1.0),
        ('highlights_lift', 'storage.highlights.lift', 'v', None, 0.0),
        ('midtones_start', 'storage.startmidtones', 'v', None, 0.2),
        ('midtones_end', 'storage.endmidtones', 'v', None, 0.7),
        ('master_saturation', 'storage.master.saturation', 'v', None, 1.0),
        ('master_contrast', 'storage.master.contrast', 'v', None, 1.0),
        ('master_gamma', 'storage.master.gamma', 'v', None, 1.0),
        ('shadows_saturation', 'storage.shadows.saturation', 'v', None, 1.0),
        ('shadows_contrast', 'storage.shadows.contrast', 'v', None, 1.0),
        ('shadows_gamma', 'storage.shadows.gamma', 'v', None, 1.0),
        ('shadows_gain', 'storage.shadows.gain', 'v', None, 1.0),
    ),
    'NODE/CompositorNodeColorMatte@4': (
        ('color_hue', 'storage.t1', 'v', None, 0.01),
        ('color_saturation', 'storage.t2', 'v', None, 0.1),
        ('color_value', 'storage.t3', 'v', None, 0.1),
    ),
    'NODE/CompositorNodeColorSpill@4': (
        ('channel', 'custom1', 'e', (0, {1: 'R', 2: 'G', 3: 'B'}), 'G'),
        ('limit_method', 'custom2', 'e', (0, {0: 'SIMPLE', 1: 'AVERAGE'}), 'SIMPLE'),
        ('limit_channel', 'storage.limchan', 'e', (0, {0: 'R', 1: 'G', 2: 'B'}), 'R'),
        ('ratio', 'storage.limscale', 'v', None, 1.0),
        ('use_unspill', 'storage.unspill', 'b', (1, False), False),
        ('unspill_red', 'storage.uspillr', 'v', None, 0.0),
        ('unspill_green', 'storage.uspillg', 'v', None, None),
        ('unspill_blue', 'storage.uspillb', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeCombYCCA': (
        ('mode', 'custom1', 'e', (0, {0: 'ITUBT601', 1: 'ITUBT709', 2: 'JFIF'}), 'ITUBT709'),
    ),
    'NODE/CompositorNodeCombineColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL', 3: 'YCC', 4: 'YUV'}), 'RGB'),
        ('ycc_mode', 'storage.ycc_mode', 'e', (0, {0: 'ITUBT601', 1: 'ITUBT709', 2: 'JFIF'}), 'ITUBT709'),
    ),
    'NODE/CompositorNodeComposite': (
        ('use_alpha', 'custom2', 'b', (1, True), True),
    ),
    'NODE/CompositorNodeConvertColorSpace': (
        ('from_color_space', 'storage.from_color_space', 's', None, None),
        ('to_color_space', 'storage.to_color_space', 's', None, None),
    ),
    'NODE/CompositorNodeCornerPin@4': (
        ('interpolation', 'custom1', 'e', (0, {0: 'NEAREST', 1: 'BILINEAR', 2: 'BICUBIC', 3: 'ANISOTROPIC'}), 'ANISOTROPIC'),
    ),
    'NODE/CompositorNodeCrop@4': (
        ('use_crop_size', 'custom1', 'b', (1, False), None),
        ('relative', 'custom2', 'b', (1, False), False),
        ('min_x', 'storage.x1', 'v', None, 0),
        ('max_x', 'storage.x2', 'v', None, None),
        ('min_y', 'storage.y1', 'v', None, None),
        ('max_y', 'storage.y2', 'v', None, 0),
        ('rel_min_x', 'custom3', 'v', None, 0.0),
        ('rel_max_x', 'custom3', 'v', None, 0.0),
        ('rel_min_y', 'custom3', 'v', None, 0.0),
        ('rel_max_y', 'custom3', 'v', None, 0.0),
        ('rel_min_x', 'storage.fac_x1', 'v', None, 0.0),
        ('rel_max_x', 'storage.fac_x2', 'v', None, 0.0),
        ('rel_min_y', 'storage.fac_y1', 'v', None, 0.0),
        ('rel_max_y', 'storage.fac_y2', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeCryptomatteV2': (
        ('source', 'custom1', 'e', (0, {0: 'RENDER', 1: 'IMAGE'}), 'RENDER'),
        ('layer_name', 'storage.layer_name', 's', None, 'ViewLayer.CryptoObject'),
        ('frame_duration', 'storage.iuser.frames', 'v', None, 0),
        ('frame_start', 'storage.iuser.sfra', 'v', None, 0),
        ('frame_offset', 'storage.iuser.offset', 'v', None, 0),
        ('use_cyclic', 'storage.iuser.cycl', 'b', (1, False), False),
        ('use_auto_refresh', 'storage.iuser.flag', 'b', (1, False), False),
        ('scene', 'id', 'r', None, None),
    ),
    'NODE/CompositorNodeDBlur@4': (
        ('iterations', 'storage.iter', 'v', None, 1),
        ('center_x', 'storage.center_x', 'v', None, 0.5),
        ('center_y', 'storage.center_y', 'v', None, 0.5),
        ('distance', 'storage.distance', 'v', None, 0.0),
        ('angle', 'storage.angle', 'v', None, 0.0),
        ('spin', 'storage.spin', 'v', None, 0.0),
        ('zoom', 'storage.zoom', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeDefocus': (
        ('bokeh', 'storage.bktype', 'e', (0, {0: 'CIRCLE', 3: 'TRIANGLE', 4: 'SQUARE', 5: 'PENTAGON', 6: 'HEXAGON', 7: 'HEPTAGON', 8: 'OCTAGON'}), 'CIRCLE'),
        ('angle', 'storage.rotation', 'v', None, 0.0),
        ('f_stop', 'storage.fstop', 'v', None, 128.0),
        ('blur_max', 'storage.maxblur', 'v', None, 16.0),
        ('use_zbuffer', 'storage.no_zbuf', 'b', (1, True), False),
        ('z_scale', 'storage.scale', 'v', None, 1.0),
        ('scene', 'id', 'r', None, None),
    ),
    'NODE/CompositorNodeDefocus@4': (
        ('bokeh', 'storage.bktype', 'e', (0, {0: 'CIRCLE', 3: 'TRIANGLE', 4: 'SQUARE', 5: 'PENTAGON', 6: 'HEXAGON', 7: 'HEPTAGON', 8: 'OCTAGON'}), 'CIRCLE'),
        ('angle', 'storage.rotation', 'v', None, 0.0),
        ('f_stop', 'storage.fstop', 'v', None, 128.0),
        ('blur_max', 'storage.maxblur', 'v', None, 16.0),
        ('use_zbuffer', 'storage.no_zbuf', 'b', (1, True), False),
        ('z_scale', 'storage.scale', 'v', None, 1.0),
        ('use_gamma_correction', 'storage.gamco', 'b', (1, False), False),
        ('threshold', 'storage.bthresh', 'v', None, None),
        ('use_preview', 'storage.preview', 'b', (1, False), None),
        ('scene', 'id', 'r', None, None),
    ),
    'NODE/CompositorNodeDenoise@4': (
        ('use_hdr', 'storage.hdr', 'b', (1, False), True),
        ('prefilter', 'storage.prefilter', 'e', (0, {0: 'FAST', 1: 'NONE', 2: 'ACCURATE'}), 'ACCURATE'),
        ('quality', 'storage.quality', 'e', (0, {0: 'FOLLOW_SCENE', 1: 'HIGH', 2: 'BALANCED', 3: 'FAST'}), 'FOLLOW_SCENE'),
    ),
    'NODE/CompositorNodeDespeckle@4': (
        ('threshold', 'custom3', 'v', None, 0.5),
        ('threshold_neighbor', 'custom4', 'v', None, 0.5),
    ),
    'NODE/CompositorNodeDiffMatte@4': (
        ('tolerance', 'storage.t1', 'v', None, 0.1),
        ('falloff', 'storage.t2', 'v', None, 0.1),
    ),
    'NODE/CompositorNodeDilateErode@4': (
        ('mode', 'custom1', 'e', (0, {0: 'STEP', 1: 'THRESHOLD', 2: 'DISTANCE', 3: 'FEATHER'}), 'STEP'),
        ('distance', 'custom2', 'v', None, 0),
        ('edge', 'custom3', 'v', None, 0.0),
        ('falloff', 'storage.falloff', 'e', (0, {0: 'SMOOTH', 1: 'SPHERE', 2: 'ROOT', 3: 'SHARP', 4: 'LINEAR', 7: 'INVERSE_SQUARE'}), 'SMOOTH'),
    ),
    'NODE/CompositorNodeDistanceMatte@4': (
        ('channel', 'storage.channel', 'e', (0, {1: 'RGB', 2: 'YCC'}), 'RGB'),
        ('tolerance', 'storage.t1', 'v', None, 0.1),
        ('falloff', 'storage.t2', 'v', None, 0.1),
    ),
    'NODE/CompositorNodeDoubleEdgeMask@4': (
        ('inner_mode', 'custom1', 'e', (0, {0: 'ALL', 1: 'ADJACENT_ONLY'}), 'ALL'),
        ('edge_mode', 'custom2', 'e', (0, {0: 'BLEED_OUT', 1: 'KEEP_IN'}), 'BLEED_OUT'),
    ),
    'NODE/CompositorNodeEllipseMask@4': (
        ('mask_type', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'NOT'}), 'ADD'),
        ('x', 'storage.x', 'v', None, 0.5),
        ('y', 'storage.y', 'v', None, 0.5),
        ('mask_width', 'storage.width', 'v', None, 0.2),
        ('mask_height', 'storage.height', 'v', None, 0.1),
        ('rotation', 'storage.rotation', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeFilter@4': (
        ('filter_type', 'custom1', 'e', (0, {0: 'SOFTEN', 1: 'SHARPEN', 2: 'LAPLACE', 3: 'SOBEL', 4: 'PREWITT', 5: 'KIRSCH', 6: 'SHADOW', 7: 'SHARPEN_DIAMOND'}), 'SOFTEN'),
    ),
    'NODE/CompositorNodeFlip@4': (
        ('axis', 'custom1', 'e', (0, {0: 'X', 1: 'Y', 2: 'XY'}), 'X'),
    ),
    'NODE/CompositorNodeGlare@4': (
        ('glare_type', 'storage.type', 'e', (0, {0: 'SIMPLE_STAR', 1: 'FOG_GLOW', 2: 'STREAKS', 3: 'GHOSTS', 4: 'BLOOM', 5: 'SUN_BEAMS'}), 'STREAKS'),
        ('quality', 'storage.quality', 'e', (0, {0: 'HIGH', 1: 'MEDIUM', 2: 'LOW'}), 'MEDIUM'),
        ('use_rotate_45', 'storage.star_45', 'b', (1, False), True),
        ('glare_type', 'storage.type', 'e', (0, {0: 'SIMPLE_STAR', 1: 'FOG_GLOW', 2: 'STREAKS', 3: 'GHOSTS', 4: 'BLOOM', 5: 'SUN_BEAMS'}), 'STREAKS'),
        ('iterations', 'storage.iter', 'v', None, 3),
        ('color_modulation', 'storage.colmod', 'v', None, 0.25),
        ('mix', 'storage.mix', 'v', None, 0.0),
        ('threshold', 'storage.threshold', 'v', None, 1.0),
        ('streaks', 'storage.angle', 'v', None, 4),
        ('angle_offset', 'storage.angle_ofs', 'v', None, 0.0),
        ('fade', 'storage.fade', 'v', None, 0.9),
        ('size', 'storage.size', 'v', None, 8),
    ),
    'NODE/CompositorNodeGroup': (
        ('node_tree', 'id', 'r', None, None),
    ),
    'NODE/CompositorNodeIDMask@4': (
        ('index', 'custom1', 'v', None, 0),
        ('use_antialiasing', 'custom2', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeImage': (
        ('image', 'id', 'r', None, None),
        ('frame_duration', 'storage.frames', 'v', None, 1),
        ('frame_start', 'storage.sfra', 'v', None, 1),
        ('frame_offset', 'storage.offset', 'v', None, 0),
        ('use_cyclic', 'storage.cycl', 'b', (1, False), False),
        ('use_auto_refresh', 'storage.flag', 'b', (1, False), True),
    ),
    'NODE/CompositorNodeImage@4': (
        ('image', 'id', 'r', None, None),
        ('frame_duration', 'storage.frames', 'v', None, 1),
        ('frame_start', 'storage.sfra', 'v', None, 1),
        ('frame_offset', 'storage.offset', 'v', None, 0),
        ('use_cyclic', 'storage.cycl', 'b', (1, False), False),
        ('use_auto_refresh', 'storage.flag', 'b', (1, False), True),
        ('use_straight_alpha_output', 'custom1', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeInpaint@4': (
        ('distance', 'custom2', 'v', None, 0),
    ),
    'NODE/CompositorNodeInvert@4': (
        ('invert_rgb', 'custom1', 'b', (1, False), True),
        ('invert_alpha', 'custom1', 'b', (2, False), False),
    ),
    'NODE/CompositorNodeKeying@4': (
        ('screen_balance', 'storage.screen_balance', 'v', None, 0.5),
        ('despill_factor', 'storage.despill_factor', 'v', None, 1.0),
        ('despill_balance', 'storage.despill_balance', 'v', None, 0.5),
        ('clip_black', 'storage.clip_black', 'v', None, 0.0),
        ('clip_white', 'storage.clip_white', 'v', None, 1.0),
        ('blur_pre', 'storage.blur_pre', 'v', None, 0),
        ('blur_post', 'storage.blur_post', 'v', None, 0),
        ('dilate_distance', 'storage.dilate_distance', 'v', None, 0),
        ('edge_kernel_radius', 'storage.edge_kernel_radius', 'v', None, 3),
        ('edge_kernel_tolerance', 'storage.edge_kernel_tolerance', 'v', None, 0.1),
        ('feather_falloff', 'storage.feather_falloff', 'e', (0, {0: 'SMOOTH', 1: 'SPHERE', 2: 'ROOT', 3: 'SHARP', 4: 'LINEAR', 7: 'INVERSE_SQUARE'}), 'SMOOTH'),
        ('feather_distance', 'storage.feather_distance', 'v', None, 0),
    ),
    'NODE/CompositorNodeKeyingScreen': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
    ),
    'NODE/CompositorNodeKeyingScreen@4': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
        ('smoothness', 'storage.smoothness', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeKuwahara@4': (
        ('variation', 'storage.variation', 'e', (0, {0: 'CLASSIC', 1: 'ANISOTROPIC'}), None),
        ('use_high_precision', 'storage.high_precision', 'b', (1, False), False),
        ('uniformity', 'storage.uniformity', 'v', None, 4),
        ('sharpness', 'storage.sharpness', 'v', None, None),
        ('eccentricity', 'storage.eccentricity', 'v', None, 1.0),
    ),
    'NODE/CompositorNodeLensdist@4': (
        ('distortion_type', 'storage.distortion_type', 'e', (1, {0: 'RADIAL', 1: 'HORIZONTAL'}), 'RADIAL'),
        ('use_projector', 'storage.distortion_type', 'b', (1, False), False),
        ('use_jitter', 'storage.jit', 'b', (1, False), False),
        ('use_fit', 'storage.fit', 'b', (1, False), False),
        ('use_projector', 'storage.proj', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeLevels@4': (
        ('channel', 'custom1', 'e', (0, {1: 'COMBINED_RGB', 2: 'RED', 3: 'GREEN', 4: 'BLUE', 5: 'LUMINANCE'}), 'COMBINED_RGB'),
    ),
    'NODE/CompositorNodeLumaMatte@4': (
        ('limit_max', 'storage.t1', 'v', None, 1.0),
        ('limit_min', 'storage.t2', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeMapRange': (
        ('use_clamp', 'custom1', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeMapUV@4': (
        ('alpha', 'custom1', 'v', None, 0),
        ('filter_type', 'custom2', 'e', (0, {0: 'NEAREST', 3: 'ANISOTROPIC'}), 'ANISOTROPIC'),
    ),
    'NODE/CompositorNodeMapValue': (
        ('use_min', 'storage.flag', 'b', (1, False), False),
        ('use_max', 'storage.flag', 'b', (2, False), False),
    ),
    'NODE/CompositorNodeMask@4': (
        ('use_feather', 'custom1', 'b', (2, True), True),
        ('use_motion_blur', 'custom1', 'b', (4, False), False),
        ('motion_blur_samples', 'custom2', 'v', None, 16),
        ('motion_blur_shutter', 'custom3', 'v', None, 0.5),
        ('size_source', 'custom1', 'e', (768, {0: 'SCENE', 256: 'FIXED', 512: 'FIXED_SCENE'}), 'SCENE'),
        ('size_x', 'storage.size_x', 'v', None, 256),
        ('size_y', 'storage.size_y', 'v', None, 256),
    ),
    'NODE/CompositorNodeMath': (
        ('operation', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'DIVIDE', 4: 'SINE', 5: 'COSINE', 6: 'TANGENT', 7: 'ARCSINE', 8: 'ARCCOSINE', 9: 'ARCTANGENT', 10: 'POWER', 11: 'LOGARITHM', 12: 'MINIMUM', 13: 'MAXIMUM', 14: 'ROUND', 15: 'LESS_THAN', 16: 'GREATER_THAN', 17: 'MODULO', 18: 'ABSOLUTE', 19: 'ARCTAN2', 20: 'FLOOR', 21: 'CEIL', 22: 'FRACT', 23: 'SQRT', 24: 'INVERSE_SQRT', 25: 'SIGN', 26: 'EXPONENT', 27: 'RADIANS', 28: 'DEGREES', 29: 'SINH', 30: 'COSH', 31: 'TANH', 32: 'TRUNC', 33: 'SNAP', 34: 'WRAP', 35: 'COMPARE', 36: 'MULTIPLY_ADD', 37: 'PINGPONG', 38: 'SMOOTH_MIN', 39: 'SMOOTH_MAX', 40: 'FLOORED_MODULO'}), 'ADD'),
        ('use_clamp', 'custom2', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeMixRGB': (
        ('blend_type', 'custom1', 'e', (0, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('use_alpha', 'custom2', 'b', (1, False), False),
        ('use_clamp', 'custom2', 'b', (2, False), False),
    ),
    'NODE/CompositorNodeMovieDistortion@4': (
        ('distortion_type', 'custom1', 'e', (0, {0: 'UNDISTORT', 1: 'DISTORT'}), 'UNDISTORT'),
    ),
    'NODE/CompositorNodeOutputFile': (
        ('active_item_index', 'storage.active_input', 'v', None, 0),
        ('directory', 'storage.base_path', 's', None, '/tmp/'),
        ('file_name', 'storage.file_name', 's', None, 'file_name'),
        ('save_as_render', 'storage.save_as_render', 'b', (1, False), True),
        ('format.media_type', 'storage.format.imtype', 'e', (0, {0: 'IMAGE', 1: 'IMAGE', 4: 'IMAGE', 14: 'IMAGE', 17: 'IMAGE', 20: 'IMAGE', 21: 'IMAGE', 22: 'IMAGE', 23: 'IMAGE', 24: 'VIDEO', 26: 'IMAGE', 27: 'IMAGE', 28: 'MULTI_LAYER_IMAGE', 30: 'IMAGE', 35: 'IMAGE'}), None),
        ('format.color_mode', 'storage.format.planes', 'e', (0, {8: 'BW', 24: 'RGB', 32: 'RGBA'}), 'RGBA'),
        ('format.color_depth', 'storage.format.depth', 'e', (0, {1: '8', 2: '8', 4: '10', 8: '12', 16: '16', 64: '32'}), None),
        ('format.quality', 'storage.format.quality', 'v', None, 90),
        ('format.compression', 'storage.format.compress', 'v', None, 15),
        ('format.use_preview', 'storage.format.flag', 'b', (2, False), False),
        ('format.exr_codec', 'storage.format.exr_codec', 'e', (0, {0: 'NONE', 1: 'PXR24', 2: 'ZIP', 3: 'PIZ', 4: 'RLE', 5: 'ZIPS', 8: 'DWAA', 9: 'DWAB'}), None),
        ('format.use_exr_interleave', 'storage.format.exr_flag', 'b', (1, True), False),
        ('format.use_jpeg2k_ycc', 'storage.format.jp2_flag', 'b', (1, False), False),
        ('format.use_jpeg2k_cinema_preset', 'storage.format.jp2_flag', 'b', (2, False), False),
        ('format.use_jpeg2k_cinema_48', 'storage.format.jp2_flag', 'b', (4, False), False),
        ('format.jpeg2k_codec', 'storage.format.jp2_codec', 'e', (0, {0: 'JP2', 1: 'J2K'}), 'JP2'),
        ('format.tiff_codec', 'storage.format.tiff_codec', 'e', (0, {0: 'DEFLATE', 1: 'LZW', 2: 'PACKBITS', 3: 'NONE'}), 'DEFLATE'),
        ('format.use_cineon_log', 'storage.format.cineon_flag', 'b', (1, False), False),
        ('format.cineon_black', 'storage.format.cineon_black', 'v', None, 0),
        ('format.cineon_white', 'storage.format.cineon_white', 'v', None, 0),
        ('format.cineon_gamma', 'storage.format.cineon_gamma', 'v', None, 0.0),
        ('format.views_format', 'storage.format.views_format', 'e', (0, {0: 'INDIVIDUAL', 1: 'STEREO_3D', 2: 'MULTIVIEW'}), 'INDIVIDUAL'),
        ('format.color_management', 'storage.format.color_management', 'e', (0, {0: 'FOLLOW_SCENE', 1: 'OVERRIDE'}), 'FOLLOW_SCENE'),
        ('format.file_format', 'storage.format.imtype', 'e', (0, {0: 'TARGA', 1: 'IRIS', 4: 'JPEG', 14: 'TARGA_RAW', 17: 'PNG', 20: 'BMP', 21: 'HDR', 22: 'TIFF', 23: 'OPEN_EXR', 26: 'CINEON', 27: 'DPX', 28: 'OPEN_EXR_MULTILAYER', 30: 'JPEG2000', 35: 'WEBP'}), None),
    ),
    'NODE/CompositorNodeOutputFile@4': (
        ('save_as_render', 'storage.save_as_render', 'b', (1, False), True),
        ('format.color_mode', 'storage.format.planes', 'e', (0, {8: 'BW', 24: 'RGB', 32: 'RGBA'}), 'RGBA'),
        ('format.color_depth', 'storage.format.depth', 'e', (0, {1: '8', 2: '8', 4: '10', 8: '12', 16: '16', 64: '32'}), None),
        ('format.quality', 'storage.format.quality', 'v', None, 90),
        ('format.compression', 'storage.format.compress', 'v', None, 15),
        ('format.use_preview', 'storage.format.flag', 'b', (2, False), False),
        ('format.exr_codec', 'storage.format.exr_codec', 'e', (0, {0: 'NONE', 1: 'PXR24', 2: 'ZIP', 3: 'PIZ', 4: 'RLE', 5: 'ZIPS', 8: 'DWAA', 9: 'DWAB'}), None),
        ('format.use_jpeg2k_ycc', 'storage.format.jp2_flag', 'b', (1, False), False),
        ('format.use_jpeg2k_cinema_preset', 'storage.format.jp2_flag', 'b', (2, False), False),
        ('format.use_jpeg2k_cinema_48', 'storage.format.jp2_flag', 'b', (4, False), False),
        ('format.jpeg2k_codec', 'storage.format.jp2_codec', 'e', (0, {0: 'JP2', 1: 'J2K'}), 'JP2'),
        ('format.tiff_codec', 'storage.format.tiff_codec', 'e', (0, {0: 'DEFLATE', 1: 'LZW', 2: 'PACKBITS', 3: 'NONE'}), 'DEFLATE'),
        ('format.use_cineon_log', 'storage.format.cineon_flag', 'b', (1, False), False),
        ('format.cineon_black', 'storage.format.cineon_black', 'v', None, 0),
        ('format.cineon_white', 'storage.format.cineon_white', 'v', None, 0),
        ('format.cineon_gamma', 'storage.format.cineon_gamma', 'v', None, 0.0),
        ('format.views_format', 'storage.format.views_format', 'e', (0, {0: 'INDIVIDUAL', 1: 'STEREO_3D', 2: 'MULTIVIEW'}), 'INDIVIDUAL'),
        ('format.color_management', 'storage.format.color_management', 'e', (0, {0: 'FOLLOW_SCENE', 1: 'OVERRIDE'}), 'FOLLOW_SCENE'),
        ('base_path', 'storage.base_path', 's', None, '/tmp/'),
        ('active_input_index', 'storage.active_input', 'v', None, 0),
        ('format.file_format', 'storage.format.imtype', 'e', (0, {0: 'TARGA', 1: 'IRIS', 4: 'JPEG', 14: 'TARGA_RAW', 17: 'PNG', 20: 'BMP', 21: 'HDR', 22: 'TIFF', 23: 'OPEN_EXR', 26: 'CINEON', 27: 'DPX', 28: 'OPEN_EXR_MULTILAYER', 30: 'JPEG2000', 35: 'WEBP'}), None),
        ('format.media_type', 'storage.format.imtype', 'e', (0, {0: 'IMAGE', 1: 'IMAGE', 4: 'IMAGE', 14: 'IMAGE', 17: 'IMAGE', 20: 'IMAGE', 21: 'IMAGE', 22: 'IMAGE', 23: 'IMAGE', 24: 'VIDEO', 26: 'IMAGE', 27: 'IMAGE', 28: 'MULTI_LAYER_IMAGE', 30: 'IMAGE', 35: 'IMAGE'}), None),
    ),
    'NODE/CompositorNodePixelate@4': (
        ('pixel_size', 'custom1', 'v', None, 1),
    ),
    'NODE/CompositorNodePlaneTrackDeform': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
        ('plane_track_name', 'storage.plane_track_name', 's', None, ''),
    ),
    'NODE/CompositorNodePlaneTrackDeform@4': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
        ('plane_track_name', 'storage.plane_track_name', 's', None, ''),
        ('use_motion_blur', 'storage.flag', 'b', (1, False), False),
        ('motion_blur_samples', 'storage.motion_blur_samples', 'v', None, 16),
        ('motion_blur_shutter', 'storage.motion_blur_shutter', 'v', None, 0.5),
    ),
    'NODE/CompositorNodePremulKey@4': (
        ('mapping', 'custom1', 'e', (0, {0: 'STRAIGHT_TO_PREMUL', 1: 'PREMUL_TO_STRAIGHT'}), 'STRAIGHT_TO_PREMUL'),
    ),
    'NODE/CompositorNodeRLayers': (
        ('scene', 'id', 'r', None, None),
    ),
    'NODE/CompositorNodeRelativeToPixel': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR'}), 'FLOAT'),
        ('reference_dimension', 'custom2', 'e', (0, {0: 'PER_DIMENSION', 1: 'X', 2: 'Y', 3: 'Greater', 4: 'Smaller', 5: 'Diagonal'}), 'X'),
    ),
    'NODE/CompositorNodeRotate@4': (
        ('filter_type', 'custom1', 'e', (0, {0: 'NEAREST', 1: 'BILINEAR', 2: 'BICUBIC'}), 'BILINEAR'),
    ),
    'NODE/CompositorNodeScale@4': (
        ('space', 'custom1', 'e', (0, {0: 'RELATIVE', 1: 'ABSOLUTE', 2: 'SCENE_SIZE', 3: 'RENDER_SIZE'}), 'RELATIVE'),
        ('frame_method', 'custom2', 'e', (0, {0: 'STRETCH', 1: 'FIT', 2: 'CROP'}), 'STRETCH'),
        ('offset_x', 'custom3', 'v', None, 0.0),
        ('offset_y', 'custom4', 'v', None, 0.0),
        ('interpolation', 'storage.interpolation', 'e', (0, {0: 'NEAREST', 1: 'BILINEAR', 2: 'BICUBIC'}), 'BILINEAR'),
    ),
    'NODE/CompositorNodeSepYCCA': (
        ('mode', 'custom1', 'e', (0, {0: 'ITUBT601', 1: 'ITUBT709', 2: 'JFIF'}), 'ITUBT709'),
    ),
    'NODE/CompositorNodeSeparateColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL', 3: 'YCC', 4: 'YUV'}), 'RGB'),
        ('ycc_mode', 'storage.ycc_mode', 'e', (0, {0: 'ITUBT601', 1: 'ITUBT709', 2: 'JFIF'}), 'ITUBT709'),
    ),
    'NODE/CompositorNodeSetAlpha@4': (
        ('mode', 'storage.mode', 'e', (0, {0: 'APPLY', 1: 'REPLACE_ALPHA'}), 'APPLY'),
    ),
    'NODE/CompositorNodeSplit@4': (
        ('axis', 'custom2', 'e', (0, {0: 'X', 1: 'Y'}), 'X'),
        ('factor', 'custom1', 'v', None, 50),
    ),
    'NODE/CompositorNodeStabilize@4': (
        ('filter_type', 'custom1', 'e', (0, {0: 'NEAREST', 1: 'BILINEAR', 2: 'BICUBIC'}), 'BILINEAR'),
        ('invert', 'custom2', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeSunBeams': (
        ('source', 'storage.source', 'v', None, (0.5, 0.5)),
        ('ray_length', 'storage.ray_length', 'v', None, None),
    ),
    'NODE/CompositorNodeSwitch@4': (
        ('check', 'custom1', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeTexture': (
        ('texture', 'id', 'r', None, None),
        ('node_output', 'custom1', 'v', None, 0),
    ),
    'NODE/CompositorNodeTime@4': (
        ('frame_start', 'custom1', 'v', None, 1),
        ('frame_end', 'custom2', 'v', None, 250),
    ),
    'NODE/CompositorNodeTonemap@4': (
        ('tonemap_type', 'storage.type', 'e', (0, {0: 'RH_SIMPLE', 1: 'RD_PHOTORECEPTOR'}), 'RD_PHOTORECEPTOR'),
        ('key', 'storage.key', 'v', None, 0.18),
        ('offset', 'storage.offset', 'v', None, 1.0),
        ('gamma', 'storage.gamma', 'v', None, 1.0),
        ('intensity', 'storage.f', 'v', None, 0.0),
        ('contrast', 'storage.m', 'v', None, 0.0),
        ('adaptation', 'storage.a', 'v', None, None),
        ('correction', 'storage.c', 'v', None, 0.0),
    ),
    'NODE/CompositorNodeTrackPos': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
        ('track_name', 'storage.track_name', 's', None, ''),
    ),
    'NODE/CompositorNodeTrackPos@4': (
        ('tracking_object', 'storage.tracking_object', 's', None, ''),
        ('track_name', 'storage.track_name', 's', None, ''),
        ('position', 'custom1', 'e', (0, {0: 'ABSOLUTE', 1: 'RELATIVE_START', 2: 'RELATIVE_FRAME', 3: 'ABSOLUTE_FRAME'}), 'ABSOLUTE'),
        ('frame_relative', 'custom2', 'v', None, 0),
    ),
    'NODE/CompositorNodeTransform@4': (
        ('filter_type', 'custom1', 'e', (0, {0: 'NEAREST', 1: 'BILINEAR', 2: 'BICUBIC'}), 'NEAREST'),
    ),
    'NODE/CompositorNodeTranslate@4': (
        ('interpolation', 'storage.interpolation', 'e', (0, {0: ('NEAREST', 'Nearest'), 1: ('BILINEAR', 'Bilinear'), 2: ('BICUBIC', 'Bicubic')}), None),
        ('use_relative', 'storage.relative', 'b', (1, False), False),
        ('wrap_axis', 'storage.wrap_axis', 'e', (0, {0: 'NONE', 1: 'XAXIS', 2: 'YAXIS', 3: 'BOTH'}), 'NONE'),
    ),
    'NODE/CompositorNodeVecBlur@4': (
        ('samples', 'storage.samples', 'v', None, 32),
        ('speed_min', 'custom1', 'v', None, 0),
        ('speed_max', 'custom2', 'v', None, 0),
        ('factor', 'storage.fac', 'v', None, 0.25),
        ('use_curved', 'custom2', 'b', (1, False), False),
        ('speed_min', 'storage.minspeed', 'v', None, 0),
        ('speed_max', 'storage.maxspeed', 'v', None, 0),
        ('use_curved', 'storage.curved', 'b', (1, False), False),
    ),
    'NODE/CompositorNodeViewer': (
        ('ui_shortcut', 'custom1', 'v', None, 0),
    ),
    'NODE/CompositorNodeViewer@4': (
        ('ui_shortcut', 'custom1', 'v', None, 0),
        ('use_alpha', 'custom2', 'b', (1, True), True),
    ),
    'NODE/CompositorNodeZcombine@4': (
        ('use_alpha', 'custom1', 'b', (1, False), False),
        ('use_antialias_z', 'custom2', 'b', (1, True), True),
    ),
    'NODE/FunctionNodeAlignEulerToVector': (
        ('axis', 'custom1', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
        ('pivot_axis', 'custom2', 'e', (0, {0: 'AUTO', 1: 'X', 2: 'Y', 3: 'Z'}), 'AUTO'),
    ),
    'NODE/FunctionNodeAlignRotationToVector': (
        ('axis', 'custom1', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('pivot_axis', 'custom2', 'e', (0, {0: 'AUTO', 1: 'X', 2: 'Y', 3: 'Z'}), 'AUTO'),
    ),
    'NODE/FunctionNodeAxesToRotation': (
        ('primary_axis', 'custom1', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('secondary_axis', 'custom2', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'X'),
    ),
    'NODE/FunctionNodeBitMath': (
        ('operation', 'custom1', 'e', (0, {0: 'AND', 1: 'OR', 2: 'XOR', 3: 'NOT', 4: 'SHIFT', 5: 'ROTATE'}), 'AND'),
    ),
    'NODE/FunctionNodeBooleanMath': (
        ('operation', 'custom1', 'e', (0, {0: 'AND', 1: 'OR', 2: 'NOT', 3: 'NAND', 4: 'NOR', 5: 'XNOR', 6: 'XOR', 7: 'IMPLY', 8: 'NIMPLY'}), 'AND'),
    ),
    'NODE/FunctionNodeCombineColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL'}), 'RGB'),
    ),
    'NODE/FunctionNodeCompare': (
        ('operation', 'storage.operation', 'e', (0, {0: 'LESS_THAN', 1: 'LESS_EQUAL', 2: 'GREATER_THAN', 3: 'GREATER_EQUAL', 4: 'EQUAL', 5: 'NOT_EQUAL'}), 'GREATER_THAN'),
        ('data_type', 'storage.data_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 6: 'INT', 7: 'STRING'}), 'FLOAT'),
        ('mode', 'storage.mode', 'e', (0, {0: 'ELEMENT', 1: 'LENGTH', 2: 'AVERAGE', 3: 'DOT_PRODUCT', 4: 'DIRECTION'}), 'ELEMENT'),
    ),
    'NODE/FunctionNodeFloatToInt': (
        ('rounding_mode', 'custom1', 'e', (0, {0: 'ROUND', 1: 'FLOOR', 2: 'CEILING', 3: 'TRUNCATE'}), 'ROUND'),
    ),
    'NODE/FunctionNodeFormatString': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/FunctionNodeHashValue': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 6: 'INT', 7: 'STRING', 14: 'ROTATION', 16: 'MATRIX'}), 'INT'),
    ),
    'NODE/FunctionNodeInputBool': (
        ('boolean', 'storage.boolean', 'b', (1, False), False),
    ),
    'NODE/FunctionNodeInputColor': (
        ('value', 'storage.color', 'v', None, (0.5, 0.5, 0.5, 1.0)),
    ),
    'NODE/FunctionNodeInputInt': (
        ('integer', 'storage.integer', 'v', None, 0),
    ),
    'NODE/FunctionNodeInputRotation': (
        ('rotation_euler', 'storage.rotation_euler', 'v', None, (0.0, 0.0, 0.0)),
    ),
    'NODE/FunctionNodeInputString': (
        ('string', 'storage.string', 's', None, ''),
    ),
    'NODE/FunctionNodeInputVector': (
        ('vector', 'storage.vector', 'v', None, (0.0, 0.0, 0.0)),
    ),
    'NODE/FunctionNodeIntegerMath': (
        ('operation', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'DIVIDE', 4: 'MULTIPLY_ADD', 5: 'POWER', 6: 'FLOORED_MODULO', 7: 'ABSOLUTE', 8: 'MINIMUM', 9: 'MAXIMUM', 10: 'GCD', 11: 'LCM', 12: 'NEGATE', 13: 'SIGN', 14: 'DIVIDE_FLOOR', 15: 'DIVIDE_CEIL', 16: 'DIVIDE_ROUND', 17: 'MODULO'}), 'ADD'),
    ),
    'NODE/FunctionNodeMatchString@4': (
        ('operation', 'custom1', 'e', (0, {0: 'STARTS_WITH', 1: 'ENDS_WITH', 2: 'CONTAINS'}), 'STARTS_WITH'),
    ),
    'NODE/FunctionNodeRandomValue': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN'}), 'FLOAT'),
    ),
    'NODE/FunctionNodeRotateEuler': (
        ('rotation_type', 'custom1', 'e', (0, {0: 'EULER', 1: 'AXIS_ANGLE'}), 'EULER'),
        ('space', 'custom2', 'e', (0, {0: 'OBJECT', 1: 'LOCAL'}), 'OBJECT'),
    ),
    'NODE/FunctionNodeRotateRotation': (
        ('rotation_space', 'custom1', 'e', (0, {0: 'GLOBAL', 1: 'LOCAL'}), 'GLOBAL'),
    ),
    'NODE/FunctionNodeSeparateColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL'}), 'RGB'),
    ),
    'NODE/FunctionNodeStringToValue': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/FunctionNodeValueToString': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeAccumulateField': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'TRANSFORM', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeAttributeDomainSize': (
        ('component', 'custom1', 'e', (0, {0: 'MESH', 1: 'POINTCLOUD', 2: 'INSTANCES', 4: 'CURVE', 6: 'GREASEPENCIL'}), 'MESH'),
    ),
    'NODE/GeometryNodeAttributeStatistic': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeBake': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeBlurAttribute': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 11: 'INT', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeCaptureAttribute': (
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeClosureOutput': (
        ('active_input_index', 'storage.input_items.active_index', 'v', None, 0),
        ('active_output_index', 'storage.output_items.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeCollectionInfo': (
        ('transform_space', 'storage.transform_space', 'e', (0, {0: 'ORIGINAL', 1: 'RELATIVE'}), 'ORIGINAL'),
    ),
    'NODE/GeometryNodeCombineBundle': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeCurveArc': (
        ('mode', 'storage.mode', 'e', (0, {0: 'POINTS', 1: 'RADIUS'}), 'RADIUS'),
    ),
    'NODE/GeometryNodeCurveHandleTypeSelection': (
        ('handle_type', 'storage.handle_type', 'e', (0, {0: 'FREE', 1: 'AUTO', 2: 'VECTOR', 3: 'ALIGN'}), 'AUTO'),
        ('mode', 'storage.mode', 'E', {1: 'LEFT', 2: 'RIGHT'}, ('LEFT', 'RIGHT')),
    ),
    'NODE/GeometryNodeCurvePrimitiveBezierSegment': (
        ('mode', 'storage.mode', 'e', (0, {0: 'POSITION', 1: 'OFFSET'}), 'POSITION'),
    ),
    'NODE/GeometryNodeCurvePrimitiveCircle': (
        ('mode', 'storage.mode', 'e', (0, {0: 'POINTS', 1: 'RADIUS'}), 'RADIUS'),
    ),
    'NODE/GeometryNodeCurvePrimitiveLine': (
        ('mode', 'storage.mode', 'e', (0, {0: 'POINTS', 1: 'DIRECTION'}), 'POINTS'),
    ),
    'NODE/GeometryNodeCurvePrimitiveQuadrilateral': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RECTANGLE', 1: 'PARALLELOGRAM', 2: 'TRAPEZOID', 3: 'KITE', 4: 'POINTS'}), 'RECTANGLE'),
    ),
    'NODE/GeometryNodeCurveSetHandles': (
        ('handle_type', 'storage.handle_type', 'e', (0, {0: 'FREE', 1: 'AUTO', 2: 'VECTOR', 3: 'ALIGN'}), 'AUTO'),
        ('mode', 'storage.mode', 'E', {1: 'LEFT', 2: 'RIGHT'}, ('LEFT', 'RIGHT')),
    ),
    'NODE/GeometryNodeCurveSplineType': (
        ('spline_type', 'storage.spline_type', 'e', (0, {0: 'CATMULL_ROM', 1: 'POLY', 2: 'BEZIER', 3: 'NURBS'}), 'POLY'),
    ),
    'NODE/GeometryNodeCurveToPoints': (
        ('mode', 'storage.mode', 'e', (0, {0: 'COUNT', 1: 'LENGTH', 2: 'EVALUATED'}), 'COUNT'),
    ),
    'NODE/GeometryNodeDeleteGeometry': (
        ('mode', 'storage.mode', 'e', (0, {0: 'ALL', 1: 'EDGE_FACE', 2: 'ONLY_FACE'}), 'ALL'),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeDistributePointsInGrid': (
        ('mode', 'custom1', 'e', (0, {0: 'DENSITY_RANDOM', 1: 'DENSITY_GRID'}), 'DENSITY_RANDOM'),
    ),
    'NODE/GeometryNodeDistributePointsInVolume@4': (
        ('mode', 'storage.mode', 'e', (0, {0: 'DENSITY_RANDOM', 1: 'DENSITY_GRID'}), 'DENSITY_RANDOM'),
    ),
    'NODE/GeometryNodeDistributePointsOnFaces': (
        ('distribute_method', 'custom1', 'e', (0, {0: 'RANDOM', 1: 'POISSON'}), 'RANDOM'),
        ('use_legacy_normal', 'custom2', 'b', (1, False), False),
    ),
    'NODE/GeometryNodeDuplicateElements': (
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'SPLINE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeEvaluateClosure': (
        ('active_input_index', 'storage.input_items.active_index', 'v', None, 0),
        ('active_output_index', 'storage.output_items.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeExtrudeMesh': (
        ('mode', 'storage.mode', 'e', (0, {0: 'VERTICES', 1: 'EDGES', 2: 'FACES'}), 'FACES'),
    ),
    'NODE/GeometryNodeFieldAtIndex': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
        ('data_type', 'custom2', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeFieldAverage': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeFieldMinAndMax': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 11: 'INT', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeFieldOnDomain': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
        ('data_type', 'custom2', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeFieldToGrid': (
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('data_type', 'storage.data_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeFieldVariance': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeFillCurve@4': (
        ('mode', 'storage.mode', 'e', (0, {0: 'TRIANGLES', 1: 'NGONS'}), 'TRIANGLES'),
    ),
    'NODE/GeometryNodeFilletCurve@4': (
        ('mode', 'storage.mode', 'e', (0, {0: 'BEZIER', 1: 'POLY'}), 'BEZIER'),
    ),
    'NODE/GeometryNodeForeachGeometryElementOutput': (
        ('active_input_index', 'storage.input_items.active_index', 'v', None, 0),
        ('active_generation_index', 'storage.generation_items.active_index', 'v', None, 0),
        ('active_main_index', 'storage.main_items.active_index', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
        ('inspection_index', 'storage.inspection_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeForeachGeometryElementOutput@4': (
        ('active_input_index', 'storage.input_items.active_index', 'v', None, 0),
        ('active_generation_index', 'storage.generation_items.active_index', 'v', None, 0),
        ('active_main_index', 'storage.main_items.active_index', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
        ('inspection_index', 'storage.inspection_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeGetNamedGrid': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeGizmoDial': (
        ('color_id', 'storage.color_id', 'e', (0, {0: 'PRIMARY', 1: 'SECONDARY', 2: 'X', 3: 'Y', 4: 'Z'}), 'PRIMARY'),
    ),
    'NODE/GeometryNodeGizmoLinear': (
        ('color_id', 'storage.color_id', 'e', (0, {0: 'PRIMARY', 1: 'SECONDARY', 2: 'X', 3: 'Y', 4: 'Z'}), 'PRIMARY'),
        ('draw_style', 'storage.draw_style', 'e', (0, {0: 'ARROW', 1: 'CROSS', 2: 'BOX'}), 'ARROW'),
    ),
    'NODE/GeometryNodeGizmoTransform': (
        ('use_translation_x', 'storage.flag', 'b', (1, False), True),
        ('use_translation_y', 'storage.flag', 'b', (2, False), True),
        ('use_translation_z', 'storage.flag', 'b', (4, False), True),
        ('use_rotation_x', 'storage.flag', 'b', (8, False), True),
        ('use_rotation_y', 'storage.flag', 'b', (16, False), True),
        ('use_rotation_z', 'storage.flag', 'b', (32, False), True),
        ('use_scale_x', 'storage.flag', 'b', (64, False), True),
        ('use_scale_y', 'storage.flag', 'b', (128, False), True),
        ('use_scale_z', 'storage.flag', 'b', (256, False), True),
    ),
    'NODE/GeometryNodeGridAdvect': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeGridInfo': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeGridPrune': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeGridVoxelize': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeGroup': (
        ('node_tree', 'id', 'r', None, None),
    ),
    'NODE/GeometryNodeImageTexture': (
        ('interpolation', 'storage.interpolation', 'e', (0, {0: 'Linear', 1: 'Closest', 2: 'Cubic'}), 'Linear'),
        ('extension', 'storage.extension', 'e', (0, {0: 'REPEAT', 1: 'EXTEND', 2: 'CLIP', 3: 'MIRROR'}), 'REPEAT'),
    ),
    'NODE/GeometryNodeIndexSwitch': (
        ('data_type', 'storage.data_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 7: 'STRING', 8: 'OBJECT', 9: 'IMAGE', 10: 'GEOMETRY', 11: 'COLLECTION', 13: 'MATERIAL', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX', 17: 'BUNDLE', 18: 'CLOSURE'}), 'GEOMETRY'),
    ),
    'NODE/GeometryNodeInputImage': (
        ('image', 'id', 'r', None, None),
    ),
    'NODE/GeometryNodeInputMaterial': (
        ('material', 'id', 'r', None, None),
    ),
    'NODE/GeometryNodeInputNamedAttribute': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeInputNormal': (
        ('legacy_corner_normals', 'custom1', 'b', (1, False), False),
    ),
    'NODE/GeometryNodeInputObject': (
        ('object', 'id', 'r', None, None),
    ),
    'NODE/GeometryNodeList': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeListGetItem': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeListLength': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeMenuSwitch': (
        ('active_index', 'storage.enum_definition.active_index', 'v', None, 1),
        ('data_type', 'storage.data_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 7: 'STRING', 8: 'OBJECT', 9: 'IMAGE', 10: 'GEOMETRY', 11: 'COLLECTION', 13: 'MATERIAL', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX', 17: 'BUNDLE', 18: 'CLOSURE'}), 'GEOMETRY'),
    ),
    'NODE/GeometryNodeMergeByDistance@4': (
        ('mode', 'storage.mode', 'e', (0, {0: 'ALL', 1: 'CONNECTED'}), 'ALL'),
    ),
    'NODE/GeometryNodeMergeLayers': (
        ('mode', 'storage.mode', 'e', (0, {0: 'MERGE_BY_NAME', 1: 'MERGE_BY_ID'}), 'MERGE_BY_NAME'),
    ),
    'NODE/GeometryNodeMeshBoolean': (
        ('operation', 'custom1', 'e', (0, {0: 'INTERSECT', 1: 'UNION', 2: 'DIFFERENCE'}), 'DIFFERENCE'),
        ('solver', 'custom2', 'e', (0, {0: 'EXACT', 1: 'FLOAT', 2: 'MANIFOLD'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeMeshCircle': (
        ('fill_type', 'storage.fill_type', 'e', (0, {0: 'NONE', 1: 'NGON', 2: 'TRIANGLE_FAN'}), 'NONE'),
    ),
    'NODE/GeometryNodeMeshCone': (
        ('fill_type', 'storage.fill_type', 'e', (0, {0: 'NONE', 1: 'NGON', 2: 'TRIANGLE_FAN'}), 'NGON'),
    ),
    'NODE/GeometryNodeMeshCylinder': (
        ('fill_type', 'storage.fill_type', 'e', (0, {0: 'NONE', 1: 'NGON', 2: 'TRIANGLE_FAN'}), 'NGON'),
    ),
    'NODE/GeometryNodeMeshLine': (
        ('mode', 'storage.mode', 'e', (0, {0: 'END_POINTS', 1: 'OFFSET'}), 'OFFSET'),
        ('count_mode', 'storage.count_mode', 'e', (0, {0: 'TOTAL', 1: 'RESOLUTION'}), 'TOTAL'),
    ),
    'NODE/GeometryNodeMeshToCurve': (
        ('mode', 'custom1', 'e', (0, {0: 'EDGES', 1: 'FACES'}), 'EDGES'),
    ),
    'NODE/GeometryNodeMeshToPoints': (
        ('mode', 'storage.mode', 'e', (0, {0: 'VERTICES', 1: 'EDGES', 2: 'FACES', 3: 'CORNERS'}), 'VERTICES'),
    ),
    'NODE/GeometryNodeMeshToVolume@4': (
        ('resolution_mode', 'storage.resolution_mode', 'e', (0, {0: 'VOXEL_AMOUNT', 1: 'VOXEL_SIZE'}), 'VOXEL_AMOUNT'),
    ),
    'NODE/GeometryNodeObjectInfo': (
        ('transform_space', 'storage.transform_space', 'e', (0, {0: 'ORIGINAL', 1: 'RELATIVE'}), 'ORIGINAL'),
    ),
    'NODE/GeometryNodePointsToVolume@4': (
        ('resolution_mode', 'storage.resolution_mode', 'e', (0, {0: 'VOXEL_AMOUNT', 1: 'VOXEL_SIZE'}), 'VOXEL_AMOUNT'),
    ),
    'NODE/GeometryNodeProximity': (
        ('target_element', 'storage.target_element', 'e', (0, {0: 'POINTS', 1: 'EDGES', 2: 'FACES'}), 'FACES'),
    ),
    'NODE/GeometryNodeRaycast': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeRaycast@4': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
        ('mapping', 'storage.mapping', 'e', (0, {0: 'INTERPOLATED', 1: 'NEAREST'}), 'INTERPOLATED'),
    ),
    'NODE/GeometryNodeRemoveAttribute@4': (
        ('pattern_mode', 'custom1', 'e', (0, {0: 'EXACT', 1: 'WILDCARD'}), 'EXACT'),
    ),
    'NODE/GeometryNodeRepeatOutput': (
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('inspection_index', 'storage.inspection_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeRepeatOutput@4': (
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('inspection_index', 'storage.inspection_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeResampleCurve': (
        ('keep_last_segment', 'storage.keep_last_segment', 'b', (1, False), True),
    ),
    'NODE/GeometryNodeResampleCurve@4': (
        ('keep_last_segment', 'storage.keep_last_segment', 'b', (1, False), True),
        ('mode', 'storage.mode', 'e', (0, {0: 'COUNT', 1: 'LENGTH', 2: 'EVALUATED'}), 'COUNT'),
    ),
    'NODE/GeometryNodeSDFGridBoolean': (
        ('operation', 'custom1', 'e', (0, {0: 'INTERSECT', 1: 'UNION', 2: 'DIFFERENCE'}), 'DIFFERENCE'),
    ),
    'NODE/GeometryNodeSampleCurve': (
        ('mode', 'storage.mode', 'e', (0, {0: 'FACTOR', 1: 'LENGTH'}), 'FACTOR'),
        ('use_all_curves', 'storage.use_all_curves', 'b', (1, False), False),
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSampleGrid': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSampleGrid@4': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
        ('interpolation_mode', 'custom2', 'e', (0, {0: 'NEAREST', 1: 'TRILINEAR', 2: 'TRIQUADRATIC'}), 'TRILINEAR'),
    ),
    'NODE/GeometryNodeSampleGridIndex': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSampleIndex': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
        ('clamp', 'storage.clamp', 'b', (1, False), False),
    ),
    'NODE/GeometryNodeSampleNearest': (
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER'}), 'POINT'),
    ),
    'NODE/GeometryNodeSampleNearestSurface': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSampleUVSurface': (
        ('data_type', 'custom1', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeScaleElements': (
        ('domain', 'custom1', 'e', (0, {1: 'EDGE', 2: 'FACE'}), 'FACE'),
    ),
    'NODE/GeometryNodeScaleElements@4': (
        ('domain', 'custom1', 'e', (0, {1: 'EDGE', 2: 'FACE'}), 'FACE'),
        ('scale_mode', 'custom2', 'e', (0, {0: 'UNIFORM', 1: 'SINGLE_AXIS'}), 'UNIFORM'),
    ),
    'NODE/GeometryNodeSeparateBundle': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeSeparateGeometry': (
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeSetCurveHandlePositions': (
        ('mode', 'storage.mode', 'e', (0, {1: 'LEFT', 2: 'RIGHT'}), 'LEFT'),
    ),
    'NODE/GeometryNodeSetCurveNormal@4': (
        ('mode', 'custom1', 'e', (0, {0: 'MINIMUM_TWIST', 1: 'Z_UP', 2: 'FREE'}), 'MINIMUM_TWIST'),
    ),
    'NODE/GeometryNodeSetGreasePencilColor': (
        ('mode', 'custom1', 'e', (0, {0: 'STROKE', 1: 'FILL'}), 'STROKE'),
    ),
    'NODE/GeometryNodeSetGreasePencilDepth': (
        ('depth_order', 'custom1', 'e', (0, {0: '2D', 4: '3D'}), '2D'),
    ),
    'NODE/GeometryNodeSetGridBackground': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSetGridTransform': (
        ('data_type', 'custom1', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 4: 'BOOLEAN', 6: 'INT'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeSetMeshNormal': (
        ('mode', 'custom1', 'e', (0, {0: 'SHARPNESS', 1: 'FREE', 2: 'TANGENT_SPACE'}), 'SHARPNESS'),
        ('domain', 'custom2', 'e', (0, {0: 'POINT', 2: 'FACE', 3: 'CORNER'}), 'POINT'),
    ),
    'NODE/GeometryNodeSetShadeSmooth': (
        ('domain', 'custom1', 'e', (0, {1: 'EDGE', 2: 'FACE'}), 'FACE'),
    ),
    'NODE/GeometryNodeSimulationOutput': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeSimulationOutput@4': (
        ('active_index', 'storage.active_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeSortElements': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'CURVE', 5: 'INSTANCE'}), 'POINT'),
    ),
    'NODE/GeometryNodeSplitToInstances': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeStoreNamedAttribute': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 17: 'BYTE_COLOR', 20: 'FLOAT4X4', 45: 'INT8', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 49: 'FLOAT2', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
        ('domain', 'storage.domain', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeStoreNamedGrid': (
        ('data_type', 'custom1', 'e', (0, {1: 'BOOLEAN', 2: 'FLOAT', 4: 'INT', 7: 'VECTOR_FLOAT', 10: 'FLOAT', 48: 'FLOAT_VECTOR', 49: 'FLOAT2'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeStringToCurves': (
        ('overflow', 'storage.overflow', 'e', (0, {0: 'OVERFLOW', 1: 'SCALE_TO_FIT', 2: 'TRUNCATE'}), 'OVERFLOW'),
        ('align_x', 'storage.align_x', 'e', (0, {0: 'LEFT', 1: 'CENTER', 2: 'RIGHT', 3: 'JUSTIFY', 4: 'FLUSH'}), 'LEFT'),
        ('align_y', 'storage.align_y', 'e', (0, {0: 'TOP_BASELINE', 1: 'TOP', 2: 'MIDDLE', 3: 'BOTTOM_BASELINE', 4: 'BOTTOM'}), 'TOP_BASELINE'),
        ('pivot_mode', 'storage.pivot_mode', 'e', (0, {0: 'MIDPOINT', 1: 'TOP_LEFT', 2: 'TOP_CENTER', 3: 'TOP_RIGHT', 4: 'BOTTOM_LEFT', 5: 'BOTTOM_CENTER', 6: 'BOTTOM_RIGHT'}), 'BOTTOM_LEFT'),
    ),
    'NODE/GeometryNodeSubdivisionSurface@4': (
        ('uv_smooth', 'storage.uv_smooth', 'e', (0, {0: 'NONE', 1: 'PRESERVE_CORNERS', 2: 'PRESERVE_CORNERS_AND_JUNCTIONS', 3: 'PRESERVE_CORNERS_JUNCTIONS_AND_CONCAVE', 4: 'PRESERVE_BOUNDARIES', 5: 'SMOOTH_ALL'}), 'PRESERVE_BOUNDARIES'),
        ('boundary_smooth', 'storage.boundary_smooth', 'e', (0, {0: 'ALL', 1: 'PRESERVE_CORNERS'}), 'ALL'),
    ),
    'NODE/GeometryNodeSwitch': (
        ('input_type', 'storage.input_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 4: 'BOOLEAN', 6: 'INT', 7: 'STRING', 8: 'OBJECT', 9: 'IMAGE', 10: 'GEOMETRY', 11: 'COLLECTION', 13: 'MATERIAL', 14: 'ROTATION', 15: 'MENU', 16: 'MATRIX', 17: 'BUNDLE', 18: 'CLOSURE'}), 'GEOMETRY'),
    ),
    'NODE/GeometryNodeToolActiveElement': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 6: 'LAYER'}), 'POINT'),
    ),
    'NODE/GeometryNodeToolSetSelection': (
        ('domain', 'custom1', 'e', (0, {0: 'POINT', 1: 'EDGE', 2: 'FACE', 4: 'CURVE'}), 'POINT'),
        ('selection_type', 'custom2', 'e', (0, {0: 'BOOLEAN', 1: 'FLOAT'}), 'BOOLEAN'),
    ),
    'NODE/GeometryNodeTransform@4': (
        ('mode', 'custom1', 'e', (0, {0: 'COMPONENTS', 1: 'MATRIX'}), 'COMPONENTS'),
    ),
    'NODE/GeometryNodeTriangulate@4': (
        ('quad_method', 'custom1', 'e', (0, {0: 'BEAUTY', 1: 'FIXED', 2: 'FIXED_ALTERNATE', 3: 'SHORTEST_DIAGONAL', 4: 'LONGEST_DIAGONAL'}), 'SHORTEST_DIAGONAL'),
        ('ngon_method', 'custom2', 'e', (0, {0: 'BEAUTY', 1: 'CLIP'}), 'BEAUTY'),
    ),
    'NODE/GeometryNodeTrimCurve': (
        ('mode', 'storage.mode', 'e', (0, {0: 'FACTOR', 1: 'LENGTH'}), 'FACTOR'),
    ),
    'NODE/GeometryNodeUVUnwrap@4': (
        ('method', 'storage.method', 'e', (0, {0: 'ANGLE_BASED', 1: 'CONFORMAL'}), 'ANGLE_BASED'),
    ),
    'NODE/GeometryNodeViewer': (
        ('ui_shortcut', 'custom1', 'v', None, 0),
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {-1: 'AUTO', 0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'AUTO'),
    ),
    'NODE/GeometryNodeViewer@4': (
        ('ui_shortcut', 'custom1', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {-1: 'AUTO', 0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'AUTO'),
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeVolumeToMesh@4': (
        ('resolution_mode', 'storage.resolution_mode', 'e', (0, {0: 'GRID', 1: 'VOXEL_AMOUNT', 2: 'VOXEL_SIZE'}), 'GRID'),
    ),
    'NODE/GeometryNodeWarning': (
        ('warning_type', 'custom1', 'e', (0, {0: 'ERROR', 1: 'WARNING', 2: 'INFO'}), 'ERROR'),
    ),
    'NODE/ShaderNodeAmbientOcclusion': (
        ('samples', 'custom1', 'v', None, 16),
        ('inside', 'custom2', 'b', (1, False), False),
        ('only_local', 'custom2', 'b', (2, False), False),
    ),
    'NODE/ShaderNodeAttribute': (
        ('attribute_type', 'storage.type', 'e', (0, {0: 'GEOMETRY', 1: 'OBJECT', 2: 'INSTANCER', 3: 'VIEW_LAYER'}), 'GEOMETRY'),
        ('attribute_name', 'storage.name', 's', None, ''),
    ),
    'NODE/ShaderNodeBevel': (
        ('samples', 'custom1', 'v', None, 4),
    ),
    'NODE/ShaderNodeBsdfAnisotropic': (
        ('distribution', 'custom1', 'e', (0, {0: 'BECKMANN', 2: 'GGX', 3: 'ASHIKHMIN_SHIRLEY', 4: 'MULTI_GGX'}), 'MULTI_GGX'),
    ),
    'NODE/ShaderNodeBsdfGlass': (
        ('distribution', 'custom1', 'e', (0, {0: 'BECKMANN', 2: 'GGX', 4: 'MULTI_GGX'}), 'MULTI_GGX'),
    ),
    'NODE/ShaderNodeBsdfHair': (
        ('component', 'custom1', 'e', (0, {0: 'Reflection', 1: 'Transmission'}), 'Reflection'),
    ),
    'NODE/ShaderNodeBsdfHairPrincipled': (
        ('model', 'storage.model', 'e', (0, {0: 'CHIANG', 1: 'HUANG'}), 'CHIANG'),
        ('parametrization', 'custom1', 'e', (0, {0: 'COLOR', 1: 'MELANIN', 2: 'ABSORPTION'}), 'COLOR'),
    ),
    'NODE/ShaderNodeBsdfMetallic': (
        ('distribution', 'custom1', 'e', (0, {0: 'BECKMANN', 2: 'GGX', 4: 'MULTI_GGX'}), 'MULTI_GGX'),
        ('fresnel_type', 'custom2', 'e', (0, {0: 'PHYSICAL_CONDUCTOR', 1: 'F82'}), 'F82'),
    ),
    'NODE/ShaderNodeBsdfPrincipled': (
        ('distribution', 'custom1', 'e', (0, {2: 'GGX', 4: 'MULTI_GGX'}), 'MULTI_GGX'),
        ('subsurface_method', 'custom2', 'e', (0, {3: 'BURLEY', 4: 'RANDOM_WALK', 5: 'RANDOM_WALK_SKIN'}), 'RANDOM_WALK'),
    ),
    'NODE/ShaderNodeBsdfRefraction': (
        ('distribution', 'custom1', 'e', (0, {0: 'BECKMANN', 2: 'GGX'}), 'BECKMANN'),
    ),
    'NODE/ShaderNodeBsdfSheen': (
        ('distribution', 'custom1', 'e', (0, {0: 'ASHIKHMIN', 1: 'MICROFIBER'}), 'MICROFIBER'),
    ),
    'NODE/ShaderNodeBsdfToon': (
        ('component', 'custom1', 'e', (0, {0: 'DIFFUSE', 1: 'GLOSSY'}), 'DIFFUSE'),
    ),
    'NODE/ShaderNodeBump': (
        ('invert', 'custom1', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeClamp': (
        ('clamp_type', 'custom1', 'e', (0, {0: 'MINMAX', 1: 'RANGE'}), 'MINMAX'),
    ),
    'NODE/ShaderNodeCombineColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL'}), 'RGB'),
    ),
    'NODE/ShaderNodeDisplacement': (
        ('space', 'custom1', 'e', (0, {1: 'OBJECT', 2: 'WORLD'}), 'OBJECT'),
    ),
    'NODE/ShaderNodeGroup': (
        ('node_tree', 'id', 'r', None, None),
    ),
    'NODE/ShaderNodeMapRange': (
        ('clamp', 'storage.clamp', 'b', (1, False), True),
        ('interpolation_type', 'storage.interpolation_type', 'e', (0, {0: 'LINEAR', 1: 'STEPPED', 2: 'SMOOTHSTEP', 3: 'SMOOTHERSTEP'}), 'LINEAR'),
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 48: 'FLOAT_VECTOR'}), 'FLOAT'),
    ),
    'NODE/ShaderNodeMapping': (
        ('vector_type', 'custom1', 'e', (0, {0: 'POINT', 1: 'TEXTURE', 2: 'VECTOR', 3: 'NORMAL'}), 'POINT'),
    ),
    'NODE/ShaderNodeMath': (
        ('operation', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'DIVIDE', 4: 'SINE', 5: 'COSINE', 6: 'TANGENT', 7: 'ARCSINE', 8: 'ARCCOSINE', 9: 'ARCTANGENT', 10: 'POWER', 11: 'LOGARITHM', 12: 'MINIMUM', 13: 'MAXIMUM', 14: 'ROUND', 15: 'LESS_THAN', 16: 'GREATER_THAN', 17: 'MODULO', 18: 'ABSOLUTE', 19: 'ARCTAN2', 20: 'FLOOR', 21: 'CEIL', 22: 'FRACT', 23: 'SQRT', 24: 'INVERSE_SQRT', 25: 'SIGN', 26: 'EXPONENT', 27: 'RADIANS', 28: 'DEGREES', 29: 'SINH', 30: 'COSH', 31: 'TANH', 32: 'TRUNC', 33: 'SNAP', 34: 'WRAP', 35: 'COMPARE', 36: 'MULTIPLY_ADD', 37: 'PINGPONG', 38: 'SMOOTH_MIN', 39: 'SMOOTH_MAX', 40: 'FLOORED_MODULO'}), 'ADD'),
        ('use_clamp', 'custom2', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeMix': (
        ('data_type', 'storage.data_type', 'e', (0, {0: 'FLOAT', 1: 'VECTOR', 2: 'RGBA', 14: 'ROTATION'}), 'FLOAT'),
        ('factor_mode', 'storage.factor_mode', 'e', (0, {0: 'UNIFORM', 1: 'NON_UNIFORM'}), 'UNIFORM'),
        ('blend_type', 'storage.blend_type', 'e', (0, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('clamp_factor', 'storage.clamp_factor', 'b', (1, False), True),
        ('clamp_result', 'storage.clamp_result', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeMixRGB': (
        ('blend_type', 'custom1', 'e', (0, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('use_alpha', 'custom2', 'b', (1, False), False),
        ('use_clamp', 'custom2', 'b', (2, False), False),
    ),
    'NODE/ShaderNodeNormalMap': (
        ('space', 'storage.space', 'e', (0, {0: 'TANGENT', 1: 'OBJECT', 2: 'WORLD', 3: 'BLENDER_OBJECT', 4: 'BLENDER_WORLD'}), 'TANGENT'),
        ('uv_map', 'storage.uv_map', 's', None, ''),
    ),
    'NODE/ShaderNodeOutputAOV': (
        ('aov_name', 'storage.name', 's', None, ''),
    ),
    'NODE/ShaderNodeOutputAOV@4': (
        ('aov_name', 'storage.name', 's', None, ''),
    ),
    'NODE/ShaderNodeOutputLight': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputLight@4': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputLineStyle': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('blend_type', 'custom1', 'e', (31, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('use_alpha', 'custom2', 'b', (1, False), False),
        ('use_clamp', 'custom2', 'b', (2, False), False),
    ),
    'NODE/ShaderNodeOutputLineStyle@4': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (3, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
        ('blend_type', 'custom1', 'e', (31, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('use_alpha', 'custom2', 'b', (1, False), False),
        ('use_clamp', 'custom2', 'b', (2, False), False),
    ),
    'NODE/ShaderNodeOutputMaterial': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputMaterial@4': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputWorld': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputWorld@4': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeRadialTiling': (
        ('normalize', 'storage.normalize', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeScript': (
        ('script', 'id', 'r', None, None),
        ('mode', 'storage.mode', 'e', (0, {0: 'INTERNAL', 1: 'EXTERNAL'}), 'INTERNAL'),
        ('use_auto_update', 'storage.flag', 'b', (1, False), False),
        ('bytecode', 'storage.bytecode', 's', None, ''),
        ('bytecode_hash', 'storage.bytecode_hash', 's', None, ''),
    ),
    'NODE/ShaderNodeSeparateColor': (
        ('mode', 'storage.mode', 'e', (0, {0: 'RGB', 1: 'HSV', 2: 'HSL'}), 'RGB'),
    ),
    'NODE/ShaderNodeSubsurfaceScattering': (
        ('falloff', 'custom1', 'e', (0, {3: 'BURLEY', 4: 'RANDOM_WALK', 5: 'RANDOM_WALK_SKIN'}), 'RANDOM_WALK'),
    ),
    'NODE/ShaderNodeTangent': (
        ('direction_type', 'storage.direction_type', 'e', (0, {0: 'RADIAL', 1: 'UV_MAP'}), 'RADIAL'),
        ('axis', 'storage.axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('uv_map', 'storage.uv_map', 's', None, ''),
    ),
    'NODE/ShaderNodeTexBrick': (
        ('offset_frequency', 'storage.offset_freq', 'v', None, 2),
        ('squash_frequency', 'storage.squash_freq', 'v', None, 2),
        ('offset', 'storage.offset', 'v', None, 0.5),
        ('squash', 'storage.squash', 'v', None, 1.0),
    ),
    'NODE/ShaderNodeTexCoord': (
        ('object', 'id', 'r', None, None),
        ('from_instancer', 'custom1', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeTexEnvironment': (
        ('image', 'id', 'r', None, None),
        ('projection', 'storage.projection', 'e', (0, {0: 'EQUIRECTANGULAR', 1: 'MIRROR_BALL'}), 'EQUIRECTANGULAR'),
        ('interpolation', 'storage.interpolation', 'e', (0, {0: 'Linear', 1: 'Closest', 2: 'Cubic', 3: 'Smart'}), 'Linear'),
    ),
    'NODE/ShaderNodeTexGabor': (
        ('gabor_type', 'storage.type', 'e', (0, {0: '2D', 1: '3D'}), '2D'),
    ),
    'NODE/ShaderNodeTexGradient': (
        ('gradient_type', 'storage.gradient_type', 'e', (0, {0: 'LINEAR', 1: 'QUADRATIC', 2: 'EASING', 3: 'DIAGONAL', 4: 'RADIAL', 5: 'QUADRATIC_SPHERE', 6: 'SPHERICAL'}), 'LINEAR'),
    ),
    'NODE/ShaderNodeTexIES': (
        ('ies', 'id', 'r', None, None),
        ('mode', 'storage.mode', 'e', (0, {0: 'INTERNAL', 1: 'EXTERNAL'}), 'INTERNAL'),
    ),
    'NODE/ShaderNodeTexImage': (
        ('image', 'id', 'r', None, None),
        ('projection', 'storage.projection', 'e', (0, {0: 'FLAT', 1: 'BOX', 2: 'SPHERE', 3: 'TUBE'}), 'FLAT'),
        ('interpolation', 'storage.interpolation', 'e', (0, {0: 'Linear', 1: 'Closest', 2: 'Cubic', 3: 'Smart'}), 'Linear'),
        ('projection_blend', 'storage.projection_blend', 'v', None, 0.0),
        ('extension', 'storage.extension', 'e', (0, {0: 'REPEAT', 1: 'EXTEND', 2: 'CLIP', 3: 'MIRROR'}), 'REPEAT'),
    ),
    'NODE/ShaderNodeTexMagic': (
        ('turbulence_depth', 'storage.depth', 'v', None, 2),
    ),
    'NODE/ShaderNodeTexNoise': (
        ('noise_dimensions', 'storage.dimensions', 'e', (0, {1: '1D', 2: '2D', 3: '3D', 4: '4D'}), '3D'),
        ('noise_type', 'storage.type', 'e', (0, {0: 'MULTIFRACTAL', 1: 'FBM', 2: 'HYBRID_MULTIFRACTAL', 3: 'RIDGED_MULTIFRACTAL', 4: 'HETERO_TERRAIN'}), 'FBM'),
        ('normalize', 'storage.normalize', 'b', (1, False), True),
    ),
    'NODE/ShaderNodeTexPointDensity': (
        ('object', 'id', 'r', None, None),
        ('point_source', 'storage.point_source', 'e', (0, {0: 'PARTICLE_SYSTEM', 1: 'OBJECT'}), 'PARTICLE_SYSTEM'),
        ('resolution', 'storage.resolution', 'v', None, 100),
        ('radius', 'storage.radius', 'v', None, 0.3),
        ('space', 'storage.space', 'e', (0, {0: 'OBJECT', 1: 'WORLD'}), 'OBJECT'),
        ('interpolation', 'storage.interpolation', 'e', (0, {0: 'Linear', 1: 'Closest', 2: 'Cubic'}), 'Linear'),
        ('particle_color_source', 'storage.color_source', 'e', (0, {1: 'PARTICLE_AGE', 2: 'PARTICLE_SPEED', 3: 'PARTICLE_VELOCITY'}), 'PARTICLE_AGE'),
        ('vertex_color_source', 'storage.ob_color_source', 'e', (0, {0: 'VERTEX_COLOR', 1: 'VERTEX_WEIGHT', 2: 'VERTEX_NORMAL'}), 'VERTEX_COLOR'),
        ('vertex_attribute_name', 'storage.vertex_attribute_name', 's', None, ''),
    ),
    'NODE/ShaderNodeTexSky': (
        ('sky_type', 'storage.sky_model', 'e', (0, {0: 'PREETHAM', 1: 'HOSEK_WILKIE', 2: ('SINGLE_SCATTERING', 'NISHITA'), 3: 'MULTIPLE_SCATTERING'}), None),
        ('sun_disc', 'storage.sun_disc', 'b', (1, False), True),
        ('sun_size', 'storage.sun_size', 'v', None, 0.009512044),
        ('sun_intensity', 'storage.sun_intensity', 'v', None, 1.0),
        ('sun_elevation', 'storage.sun_elevation', 'v', None, 0.2617994),
        ('sun_rotation', 'storage.sun_rotation', 'v', None, 0.0),
        ('altitude', 'storage.altitude', 'v', None, None),
        ('air_density', 'storage.air_density', 'v', None, 1.0),
        ('aerosol_density|dust_density', 'storage.dust_density', 'v', None, 1.0),
        ('ozone_density', 'storage.ozone_density', 'v', None, 1.0),
        ('sun_direction', 'storage.sun_direction', 'v', None, (0.0, 0.0, 1.0)),
        ('turbidity', 'storage.turbidity', 'v', None, 2.2),
        ('ground_albedo', 'storage.ground_albedo', 'v', None, 0.3),
    ),
    'NODE/ShaderNodeTexSky@4': (
        ('sky_type', 'storage.sky_model', 'e', (0, {0: 'PREETHAM', 1: 'HOSEK_WILKIE', 2: ('SINGLE_SCATTERING', 'NISHITA'), 3: 'MULTIPLE_SCATTERING'}), None),
        ('sun_disc', 'storage.sun_disc', 'b', (1, False), True),
        ('sun_size', 'storage.sun_size', 'v', None, 0.009512044),
        ('sun_intensity', 'storage.sun_intensity', 'v', None, 1.0),
        ('sun_elevation', 'storage.sun_elevation', 'v', None, 0.2617994),
        ('sun_rotation', 'storage.sun_rotation', 'v', None, 0.0),
        ('altitude', 'storage.altitude', 'v', None, None),
        ('air_density', 'storage.air_density', 'v', None, 1.0),
        ('ozone_density', 'storage.ozone_density', 'v', None, 1.0),
        ('sun_direction', 'storage.sun_direction', 'v', None, (0.0, 0.0, 1.0)),
        ('turbidity', 'storage.turbidity', 'v', None, 2.2),
        ('ground_albedo', 'storage.ground_albedo', 'v', None, 0.3),
        ('dust_density', 'storage.dust_density', 'v', None, 1.0),
    ),
    'NODE/ShaderNodeTexVoronoi': (
        ('voronoi_dimensions', 'storage.dimensions', 'e', (0, {1: '1D', 2: '2D', 3: '3D', 4: '4D'}), '3D'),
        ('distance', 'storage.distance', 'e', (0, {0: 'EUCLIDEAN', 1: 'MANHATTAN', 2: 'CHEBYCHEV', 3: 'MINKOWSKI'}), 'EUCLIDEAN'),
        ('feature', 'storage.feature', 'e', (0, {0: 'F1', 1: 'F2', 2: 'SMOOTH_F1', 3: 'DISTANCE_TO_EDGE', 4: 'N_SPHERE_RADIUS'}), 'F1'),
        ('normalize', 'storage.normalize', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeTexWave': (
        ('wave_type', 'storage.wave_type', 'e', (0, {0: 'BANDS', 1: 'RINGS'}), 'BANDS'),
        ('bands_direction', 'storage.bands_direction', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z', 3: 'DIAGONAL'}), 'X'),
        ('rings_direction', 'storage.rings_direction', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z', 3: 'SPHERICAL'}), 'X'),
        ('wave_profile', 'storage.wave_profile', 'e', (0, {0: 'SIN', 1: 'SAW', 2: 'TRI'}), 'SIN'),
    ),
    'NODE/ShaderNodeTexWhiteNoise': (
        ('noise_dimensions', 'custom1', 'e', (0, {1: '1D', 2: '2D', 3: '3D', 4: '4D'}), '3D'),
    ),
    'NODE/ShaderNodeUVAlongStroke': (
        ('use_tips', 'custom1', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeUVMap': (
        ('from_instancer', 'custom1', 'b', (1, False), False),
        ('uv_map', 'storage.uv_map', 's', None, ''),
    ),
    'NODE/ShaderNodeVectorDisplacement': (
        ('space', 'custom1', 'e', (0, {0: 'TANGENT', 1: 'OBJECT', 2: 'WORLD'}), 'TANGENT'),
    ),
    'NODE/ShaderNodeVectorMath': (
        ('operation', 'custom1', 'e', (0, {0: 'ADD', 1: 'SUBTRACT', 2: 'MULTIPLY', 3: 'DIVIDE', 4: 'CROSS_PRODUCT', 5: 'PROJECT', 6: 'REFLECT', 7: 'DOT_PRODUCT', 8: 'DISTANCE', 9: 'LENGTH', 10: 'SCALE', 11: 'NORMALIZE', 12: 'SNAP', 13: 'FLOOR', 14: 'CEIL', 15: 'MODULO', 16: 'FRACTION', 17: 'ABSOLUTE', 18: 'MINIMUM', 19: 'MAXIMUM', 20: 'WRAP', 21: 'SINE', 22: 'COSINE', 23: 'TANGENT', 24: 'REFRACT', 25: 'FACEFORWARD', 26: 'MULTIPLY_ADD', 27: 'POWER', 28: 'SIGN'}), 'ADD'),
    ),
    'NODE/ShaderNodeVectorRotate': (
        ('rotation_type', 'custom1', 'e', (0, {0: 'AXIS_ANGLE', 1: 'X_AXIS', 2: 'Y_AXIS', 3: 'Z_AXIS', 4: 'EULER_XYZ'}), 'AXIS_ANGLE'),
        ('invert', 'custom2', 'b', (1, False), False),
    ),
    'NODE/ShaderNodeVectorTransform': (
        ('vector_type', 'storage.type', 'e', (0, {0: 'VECTOR', 1: 'POINT', 2: 'NORMAL'}), 'VECTOR'),
        ('convert_from', 'storage.convert_from', 'e', (0, {0: 'WORLD', 1: 'OBJECT', 2: 'CAMERA'}), 'WORLD'),
        ('convert_to', 'storage.convert_to', 'e', (0, {0: 'WORLD', 1: 'OBJECT', 2: 'CAMERA'}), 'OBJECT'),
    ),
    'NODE/ShaderNodeVertexColor': (
        ('layer_name', 'storage.layer_name', 's', None, ''),
    ),
    'NODE/ShaderNodeVolumeCoefficients': (
        ('phase', 'custom1', 'e', (0, {0: 'HENYEY_GREENSTEIN', 1: 'FOURNIER_FORAND', 2: 'DRAINE', 3: 'RAYLEIGH', 4: 'MIE'}), 'HENYEY_GREENSTEIN'),
    ),
    'NODE/ShaderNodeVolumeScatter': (
        ('phase', 'custom1', 'e', (0, {0: 'HENYEY_GREENSTEIN', 1: 'FOURNIER_FORAND', 2: 'DRAINE', 3: 'RAYLEIGH', 4: 'MIE'}), 'HENYEY_GREENSTEIN'),
    ),
    'NODE/ShaderNodeWireframe': (
        ('use_pixel_size', 'custom1', 'b', (1, False), False),
    ),
    'OBJECT': (
        ('track_axis', 'trackflag', 'e', (0, {0: 'POS_X', 1: 'POS_Y', 2: 'POS_Z', 3: 'NEG_X', 4: 'NEG_Y', 5: 'NEG_Z'}), 'POS_Y'),
        ('up_axis', 'upflag', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('delta_rotation_quaternion', 'dquat', 'v', None, (1.0, 0.0, 0.0, 0.0)),
        ('lock_location', 'protectflag', 'B', ((1, 2, 4), False), (False, False, False)),
        ('lock_rotation', 'protectflag', 'B', ((8, 16, 32), False), (False, False, False)),
        ('lock_scale', 'protectflag', 'B', ((64, 128, 256), False), (False, False, False)),
        ('empty_display_type', 'empty_drawtype', 'e', (0, {1: 'ARROWS', 2: 'PLAIN_AXES', 3: 'CIRCLE', 4: 'SINGLE_ARROW', 5: 'CUBE', 6: 'SPHERE', 7: 'CONE', 8: 'IMAGE'}), 'PLAIN_AXES'),
        ('empty_display_size', 'empty_drawsize', 'v', None, 1.0),
        ('empty_image_offset', 'ima_ofs', 'v', None, (-0.5, -0.5)),
        ('empty_image_depth', 'empty_image_depth', 'e', (0, {0: 'DEFAULT', 1: 'FRONT', 2: 'BACK'}), 'DEFAULT'),
        ('show_empty_image_perspective', 'empty_image_visibility_flag', 'b', (1, True), True),
        ('show_empty_image_orthographic', 'empty_image_visibility_flag', 'b', (2, True), True),
        ('use_empty_image_alpha', 'empty_image_flag', 'b', (1, False), False),
        ('empty_image_side', 'empty_image_visibility_flag', 'e', (12, {0: 'DOUBLE_SIDED', 4: 'FRONT', 8: 'BACK'}), 'DOUBLE_SIDED'),
        ('pass_index', 'index', 'v', None, 0),
        ('color', 'col', 'v', None, (1.0, 1.0, 1.0, 1.0)),
        ('hide_select', 'restrictflag', 'b', (2, False), False),
        ('show_instancer_for_render', 'duplicator_visibility_flag', 'b', (2, False), True),
        ('show_instancer_for_viewport', 'duplicator_visibility_flag', 'b', (1, False), True),
        ('visible_camera', 'restrictflag', 'b', (8, True), True),
        ('visible_diffuse', 'restrictflag', 'b', (16, True), True),
        ('visible_glossy', 'restrictflag', 'b', (32, True), True),
        ('visible_transmission', 'restrictflag', 'b', (64, True), True),
        ('visible_volume_scatter', 'restrictflag', 'b', (128, True), True),
        ('visible_shadow', 'restrictflag', 'b', (256, True), True),
        ('is_holdout', 'restrictflag', 'b', (512, False), False),
        ('is_shadow_catcher', 'restrictflag', 'b', (1024, False), False),
        ('instance_type', 'transflag', 'e', (784, {0: 'NONE', 16: 'VERTS', 256: 'COLLECTION', 512: 'FACES'}), 'NONE'),
        ('use_instance_vertices_rotation', 'transflag', 'b', (32, False), False),
        ('use_instance_faces_scale', 'transflag', 'b', (1024, False), False),
        ('instance_faces_scale', 'dupfacesca', 'v', None, 1.0),
        ('instance_collection', 'dup_group', 'r', None, None),
        ('display_type', 'dt', 'e', (0, {1: 'BOUNDS', 2: 'WIRE', 3: 'SOLID', 5: 'TEXTURED'}), 'TEXTURED'),
        ('show_bounds', 'dtx', 'b', (1, False), False),
        ('display_bounds_type', 'boundtype', 'e', (0, {0: 'BOX', 1: 'SPHERE', 2: 'CYLINDER', 3: 'CONE', 7: 'CAPSULE'}), 'BOX'),
        ('show_name', 'dtx', 'b', (8, False), False),
        ('show_axis', 'dtx', 'b', (2, False), False),
        ('show_texture_space', 'dtx', 'b', (4, False), False),
        ('show_wire', 'dtx', 'b', (32, False), False),
        ('show_all_edges', 'dtx', 'b', (256, False), False),
        ('show_transparent', 'dtx', 'b', (128, False), False),
        ('show_in_front', 'dtx', 'b', (64, False), False),
    ),
    'PARTICLES': (
        ('active_texture_index', 'texact', 'v', None, 0),
        ('use_react_start_end', 'flag', 'b', (1, False), False),
        ('use_react_multiple', 'flag', 'b', (2, False), False),
        ('use_regrow_hair', 'flag', 'b', (16, False), False),
        ('show_unborn', 'flag', 'b', (32, False), False),
        ('use_dead', 'flag', 'b', (64, False), False),
        ('use_emit_random', 'flag', 'b', (128, False), True),
        ('use_even_distribution', 'flag', 'b', (256, False), True),
        ('use_die_on_collision', 'flag', 'b', (4096, False), False),
        ('use_size_deflect', 'flag', 'b', (8192, False), False),
        ('use_rotations', 'flag', 'b', (512, False), False),
        ('use_dynamic_rotation', 'flag', 'b', (16384, False), False),
        ('use_multiply_size_mass', 'flag', 'b', (65536, False), False),
        ('use_advanced_hair', 'flag', 'b', (32768, True), False),
        ('lock_boids_to_surface', 'flag', 'b', (524288, False), False),
        ('use_hair_bspline', 'flag', 'b', (1024, False), False),
        ('invert_grid', 'flag', 'b', (67108864, False), False),
        ('hexagonal_grid', 'flag', 'b', (16777216, False), False),
        ('apply_effector_to_children', 'flag', 'b', (134217728, False), False),
        ('create_long_hair_children', 'flag', 'b', (268435456, False), False),
        ('apply_guide_to_children', 'flag', 'b', (1073741824, False), False),
        ('use_self_effect', 'flag', 'b', (4194304, False), False),
        ('type', 'type', 'e', (0, {0: 'EMITTER', 2: 'HAIR'}), 'EMITTER'),
        ('emit_from', 'from_', 'e', (0, {0: 'VERT', 1: 'FACE', 2: 'VOLUME'}), 'FACE'),
        ('distribution', 'distr', 'e', (0, {0: 'JIT', 1: 'RAND', 2: 'GRID'}), 'JIT'),
        ('physics_type', 'phystype', 'e', (0, {0: 'NO', 1: 'NEWTON', 2: 'KEYED', 3: 'BOIDS', 4: 'FLUID'}), 'NEWTON'),
        ('rotation_mode', 'rotmode', 'e', (0, {0: 'NONE', 1: 'NOR', 2: 'VEL', 3: 'GLOB_X', 4: 'GLOB_Y', 5: 'GLOB_Z', 6: 'OB_X', 7: 'OB_Y', 8: 'OB_Z', 9: 'NOR_TAN'}), 'VEL'),
        ('angular_velocity_mode', 'avemode', 'e', (0, {0: 'NONE', 1: 'VELOCITY', 2: 'RAND', 3: 'HORIZONTAL', 4: 'VERTICAL', 5: 'GLOBAL_X', 6: 'GLOBAL_Y', 7: 'GLOBAL_Z'}), 'VELOCITY'),
        ('react_event', 'reactevent', 'e', (0, {0: 'DEATH', 1: 'COLLIDE', 2: 'NEAR'}), 'DEATH'),
        ('show_guide_hairs', 'draw', 'b', (131072, False), False),
        ('show_hair_grid', 'draw', 'b', (262144, False), False),
        ('show_velocity', 'draw', 'b', (1, False), False),
        ('show_size', 'draw', 'b', (4, False), False),
        ('show_health', 'draw', 'b', (16, False), False),
        ('use_absolute_path_time', 'draw', 'b', (32, False), False),
        ('use_parent_particles', 'draw', 'b', (256, False), False),
        ('show_number', 'draw', 'b', (512, False), False),
        ('use_collection_pick_random', 'draw', 'b', (1024, False), False),
        ('use_collection_count', 'draw', 'b', (64, False), False),
        ('use_global_instance', 'draw', 'b', (2, False), False),
        ('use_rotation_instance', 'draw', 'b', (128, False), False),
        ('use_scale_instance', 'draw', 'b', (65536, True), True),
        ('use_render_adaptive', 'draw', 'b', (2048, False), False),
        ('use_velocity_length', 'draw', 'b', (4096, False), False),
        ('use_whole_collection', 'draw', 'b', (16384, False), False),
        ('use_strand_primitive', 'draw', 'b', (32768, False), False),
        ('display_method', 'draw_as', 'e', (0, {0: 'NONE', 1: 'DOT', 2: 'CIRC', 3: 'CROSS', 4: 'AXIS', 10: 'RENDER'}), 'RENDER'),
        ('render_type', 'ren_as', 'e', (0, {0: 'NONE', 1: 'HALO', 5: 'LINE', 6: 'PATH', 7: 'OBJECT', 8: 'COLLECTION'}), 'HALO'),
        ('display_color', 'draw_col', 'e', (0, {0: 'NONE', 1: 'MATERIAL', 2: 'VELOCITY', 3: 'ACCELERATION'}), 'MATERIAL'),
        ('display_size', 'draw_size', 'v', None, 0.1),
        ('child_type', 'childtype', 'e', (0, {0: 'NONE', 1: 'SIMPLE', 2: 'INTERPOLATED'}), 'NONE'),
        ('display_step', 'draw_step', 'v', None, 2),
        ('render_step', 'ren_step', 'v', None, 3),
        ('hair_step', 'hair_step', 'v', None, 5),
        ('bending_random', 'bending_random', 'v', None, 0.0),
        ('keys_step', 'keys_step', 'v', None, 5),
        ('adaptive_angle', 'adapt_angle', 'v', None, 5),
        ('adaptive_pixel', 'adapt_pix', 'v', None, 3),
        ('display_percentage', 'disp', 'v', None, 100),
        ('material', 'omat', 'v', None, 1),
        ('integrator', 'integrator', 'e', (0, {0: 'EULER', 1: 'MIDPOINT', 2: 'RK4', 3: 'VERLET'}), 'MIDPOINT'),
        ('kink', 'kink', 'e', (0, {0: 'NO', 1: 'CURL', 2: 'RADIAL', 3: 'WAVE', 4: 'BRAID', 5: 'SPIRAL'}), 'NO'),
        ('kink_axis', 'kink_axis', 'e', (0, {0: 'X', 1: 'Y', 2: 'Z'}), 'Z'),
        ('color_maximum', 'color_vec_max', 'v', None, 1.0),
        ('frame_start', 'sta', 'v', None, 1.0),
        ('frame_end', 'end', 'v', None, 200.0),
        ('lifetime', 'lifetime', 'v', None, 50.0),
        ('lifetime_random', 'randlife', 'v', None, 0.0),
        ('time_tweak', 'timetweak', 'v', None, 1.0),
        ('timestep', 'timetweak', 'S', 0.04, 0.04),
        ('use_adaptive_subframes', 'time_flag', 'b', (1, False), False),
        ('subframes', 'subframes', 'v', None, 0),
        ('courant_target', 'courant_target', 'v', None, 0.2),
        ('jitter_factor', 'jitfac', 'v', None, 1.0),
        ('effect_hair', 'eff_hair', 'v', None, 0.0),
        ('count', 'totpart', 'v', None, 1000),
        ('userjit', 'userjit', 'v', None, 0),
        ('grid_resolution', 'grid_res', 'v', None, 10),
        ('grid_random', 'grid_rand', 'v', None, 0.0),
        ('effector_amount', 'effector_amount', 'v', None, 0),
        ('normal_factor', 'normfac', 'v', None, 1.0),
        ('object_factor', 'obfac', 'v', None, 0.0),
        ('factor_random', 'randfac', 'v', None, 0.0),
        ('particle_factor', 'partfac', 'v', None, 0.0),
        ('tangent_factor', 'tanfac', 'v', None, 0.0),
        ('tangent_phase', 'tanphase', 'v', None, 0.0),
        ('reactor_factor', 'reactfac', 'v', None, 0.0),
        ('object_align_factor', 'ob_vel', 'v', None, (0.0, 0.0, 0.0)),
        ('angular_velocity_factor', 'avefac', 'v', None, 0.0),
        ('phase_factor', 'phasefac', 'v', None, 0.0),
        ('rotation_factor_random', 'randrotfac', 'v', None, 0.0),
        ('phase_factor_random', 'randphasefac', 'v', None, 0.0),
        ('hair_length', 'normfac', 'S', 4.0, 4.0),
        ('mass', 'mass', 'v', None, 1.0),
        ('particle_size', 'size', 'v', None, 0.05),
        ('size_random', 'randsize', 'v', None, 0.0),
        ('collision_collection', 'collision_group', 'r', None, None),
        ('drag_factor', 'dragfac', 'v', None, 0.0),
        ('brownian_factor', 'brownfac', 'v', None, 0.0),
        ('damping', 'dampfac', 'v', None, 0.0),
        ('length_random', 'randlength', 'v', None, 0.0),
        ('child_percent', 'child_nbr', 'v', None, 10),
        ('rendered_child_count', 'ren_child_nbr', 'v', None, 100),
        ('virtual_parents', 'parents', 'v', None, 0.0),
        ('child_size', 'childsize', 'v', None, 1.0),
        ('child_size_random', 'childrandsize', 'v', None, 0.0),
        ('child_radius', 'childrad', 'v', None, 0.2),
        ('child_roundness', 'childflat', 'v', None, 0.0),
        ('clump_factor', 'clumpfac', 'v', None, 0.0),
        ('clump_shape', 'clumppow', 'v', None, 0.0),
        ('use_clump_curve', 'child_flag', 'b', (2, False), False),
        ('use_clump_noise', 'child_flag', 'b', (1, False), False),
        ('clump_noise_size', 'clump_noise_size', 'v', None, 1.0),
        ('kink_amplitude', 'kink_amp', 'v', None, 0.2),
        ('kink_amplitude_clump', 'kink_amp_clump', 'v', None, 1.0),
        ('kink_amplitude_random', 'kink_amp_random', 'v', None, 0.0),
        ('kink_frequency', 'kink_freq', 'v', None, 2.0),
        ('kink_shape', 'kink_shape', 'v', None, 0.0),
        ('kink_flat', 'kink_flat', 'v', None, 0.0),
        ('kink_extra_steps', 'kink_extra_steps', 'v', None, 4),
        ('kink_axis_random', 'kink_axis_random', 'v', None, 0.0),
        ('roughness_1', 'rough1', 'v', None, 0.0),
        ('roughness_1_size', 'rough1_size', 'v', None, 1.0),
        ('roughness_2', 'rough2', 'v', None, 0.0),
        ('roughness_2_size', 'rough2_size', 'v', None, 1.0),
        ('roughness_2_threshold', 'rough2_thres', 'v', None, 0.0),
        ('roughness_endpoint', 'rough_end', 'v', None, 0.0),
        ('roughness_end_shape', 'rough_end_shape', 'v', None, 1.0),
        ('use_roughness_curve', 'child_flag', 'b', (4, False), False),
        ('child_length', 'clength', 'v', None, 1.0),
        ('child_length_threshold', 'clength_thres', 'v', None, 0.0),
        ('child_parting_factor', 'parting_fac', 'v', None, 0.0),
        ('child_parting_min', 'parting_min', 'v', None, 0.0),
        ('child_parting_max', 'parting_max', 'v', None, 0.0),
        ('branch_threshold', 'branch_thres', 'v', None, 0.0),
        ('line_length_tail', 'draw_line.0', 'v', None, 0.5),
        ('line_length_head', 'draw_line.1', 'v', None, 0.0),
        ('path_start', 'path_start', 'v', None, 0.0),
        ('trail_count', 'trail_count', 'v', None, 0),
        ('keyed_loops', 'keyed_loops', 'v', None, 1),
        ('use_modifier_stack', 'use_modifier_stack', 'b', (1, False), False),
        ('instance_collection', 'dup_group', 'r', None, None),
        ('instance_object', 'dup_ob', 'r', None, None),
        ('twist', 'twist', 'v', None, 0.0),
        ('use_twist_curve', 'child_flag', 'b', (8, False), False),
        ('use_close_tip', 'shape_flag', 'b', (1, False), True),
        ('shape', 'shape', 'v', None, 0.0),
        ('root_radius', 'rad_root', 'v', None, 1.0),
        ('tip_radius', 'rad_tip', 'v', None, 0.0),
        ('radius_scale', 'rad_scale', 'v', None, 0.01),
        ('effector_weights.apply_to_hair_growing', 'effector_weights.flag', 'b', (1, False), False),
        ('effector_weights.collection', 'effector_weights.group', 'r', None, None),
        ('effector_weights.gravity', 'effector_weights.global_gravity', 'v', None, 1.0),
        ('effector_weights.all', 'effector_weights.weight.0', 'v', None, 1.0),
        ('effector_weights.force', 'effector_weights.weight.1', 'v', None, 1.0),
        ('effector_weights.vortex', 'effector_weights.weight.2', 'v', None, 1.0),
        ('effector_weights.magnetic', 'effector_weights.weight.3', 'v', None, 1.0),
        ('effector_weights.wind', 'effector_weights.weight.4', 'v', None, 1.0),
        ('effector_weights.curve_guide', 'effector_weights.weight.5', 'v', None, 1.0),
        ('effector_weights.texture', 'effector_weights.weight.6', 'v', None, 1.0),
        ('effector_weights.harmonic', 'effector_weights.weight.7', 'v', None, 1.0),
        ('effector_weights.charge', 'effector_weights.weight.8', 'v', None, 1.0),
        ('effector_weights.lennardjones', 'effector_weights.weight.9', 'v', None, 1.0),
        ('effector_weights.boid', 'effector_weights.weight.10', 'v', None, 1.0),
        ('effector_weights.turbulence', 'effector_weights.weight.11', 'v', None, 1.0),
        ('effector_weights.drag', 'effector_weights.weight.12', 'v', None, 1.0),
        ('effector_weights.smokeflow', 'effector_weights.weight.13', 'v', None, 1.0),
    ),
    'PARTICLESYSTEM': (
        ('seed', 'seed', 'v', None, 0),
        ('child_seed', 'child_seed', 'v', None, 0),
        ('reactor_target_object', 'target_ob', 'r', None, None),
        ('reactor_target_particle_system', 'target_psys', 'v', None, 0),
        ('use_keyed_timing', 'flag', 'b', (8, False), False),
        ('vertex_group_density', 'vgroup.0', 'g', None, ''),
        ('invert_vertex_group_density', 'vg_neg', 'b', (1, False), False),
        ('vertex_group_velocity', 'vgroup.1', 'g', None, ''),
        ('invert_vertex_group_velocity', 'vg_neg', 'b', (2, False), False),
        ('vertex_group_length', 'vgroup.2', 'g', None, ''),
        ('invert_vertex_group_length', 'vg_neg', 'b', (4, False), False),
        ('vertex_group_clump', 'vgroup.3', 'g', None, ''),
        ('invert_vertex_group_clump', 'vg_neg', 'b', (8, False), False),
        ('vertex_group_kink', 'vgroup.4', 'g', None, ''),
        ('invert_vertex_group_kink', 'vg_neg', 'b', (16, False), False),
        ('vertex_group_roughness_1', 'vgroup.5', 'g', None, ''),
        ('invert_vertex_group_roughness_1', 'vg_neg', 'b', (32, False), False),
        ('vertex_group_roughness_2', 'vgroup.6', 'g', None, ''),
        ('invert_vertex_group_roughness_2', 'vg_neg', 'b', (64, False), False),
        ('vertex_group_roughness_end', 'vgroup.7', 'g', None, ''),
        ('invert_vertex_group_roughness_end', 'vg_neg', 'b', (128, False), False),
        ('vertex_group_size', 'vgroup.8', 'g', None, ''),
        ('invert_vertex_group_size', 'vg_neg', 'b', (256, False), False),
        ('vertex_group_tangent', 'vgroup.9', 'g', None, ''),
        ('invert_vertex_group_tangent', 'vg_neg', 'b', (512, False), False),
        ('vertex_group_rotation', 'vgroup.10', 'g', None, ''),
        ('invert_vertex_group_rotation', 'vg_neg', 'b', (1024, False), False),
        ('vertex_group_field', 'vgroup.11', 'g', None, ''),
        ('invert_vertex_group_field', 'vg_neg', 'b', (2048, False), False),
        ('vertex_group_twist', 'vgroup.12', 'g', None, ''),
        ('invert_vertex_group_twist', 'vg_neg', 'b', (4096, False), False),
        ('parent', 'parent', 'r', None, None),
        ('use_hair_dynamics', 'flag', 'b', (4, False), False),
    ),
    'POSEBONE': (
        ('bbone_rollin', 'roll1', 'v', None, 0.0),
        ('bbone_rollout', 'roll2', 'v', None, 0.0),
        ('bbone_curveinx', 'curveInX', 'v', None, 0.0),
        ('bbone_curveinz', 'curveInY', 'v', None, 0.0),
        ('bbone_curveoutx', 'curveOutX', 'v', None, 0.0),
        ('bbone_curveoutz', 'curveOutY', 'v', None, 0.0),
        ('bbone_easein', 'ease1', 'v', None, 0.0),
        ('bbone_easeout', 'ease2', 'v', None, 0.0),
        ('bbone_scalein', 'scale_in', 'v', None, (1.0, 1.0, 1.0)),
        ('bbone_scaleout', 'scale_out', 'v', None, (1.0, 1.0, 1.0)),
        ('lock_ik_x', 'ikflag', 'b', (1, False), False),
        ('lock_ik_y', 'ikflag', 'b', (2, False), False),
        ('lock_ik_z', 'ikflag', 'b', (4, False), False),
        ('use_ik_limit_x', 'ikflag', 'b', (8, False), False),
        ('use_ik_limit_y', 'ikflag', 'b', (16, False), False),
        ('use_ik_limit_z', 'ikflag', 'b', (32, False), False),
        ('use_ik_rotation_control', 'ikflag', 'b', (64, False), False),
        ('use_ik_linear_control', 'ikflag', 'b', (128, False), False),
        ('ik_min_x', 'limitmin.0', 'v', None, -3.141593),
        ('ik_max_x', 'limitmax.0', 'v', None, 3.141593),
        ('ik_min_y', 'limitmin.1', 'v', None, -3.141593),
        ('ik_max_y', 'limitmax.1', 'v', None, 3.141593),
        ('ik_min_z', 'limitmin.2', 'v', None, -3.141593),
        ('ik_max_z', 'limitmax.2', 'v', None, 3.141593),
        ('ik_stiffness_x', 'stiffness.0', 'v', None, 0.0),
        ('ik_stiffness_y', 'stiffness.1', 'v', None, 0.0),
        ('ik_stiffness_z', 'stiffness.2', 'v', None, 0.0),
        ('ik_stretch', 'ikstretch', 'v', None, 0.0),
        ('ik_rotation_weight', 'ikrotweight', 'v', None, 0.0),
        ('ik_linear_weight', 'iklinweight', 'v', None, 0.0),
        ('custom_shape', 'custom', 'r', None, None),
        ('custom_shape_scale_xyz', 'custom_scale_xyz', 'v', None, (1.0, 1.0, 1.0)),
        ('custom_shape_translation', 'custom_translation', 'v', None, (0.0, 0.0, 0.0)),
        ('custom_shape_rotation_euler', 'custom_rotation_euler', 'v', None, (0.0, 0.0, 0.0)),
        ('use_transform_at_custom_shape', 'flag', 'b', (16, False), False),
        ('use_transform_around_custom_shape', 'flag', 'b', (32, False), False),
        ('use_custom_shape_bone_size', 'drawflag', 'b', (1, True), True),
        ('custom_shape_wire_width', 'custom_shape_wire_width', 'v', None, 1.0),
        ('lock_location', 'protectflag', 'B', ((1, 2, 4), False), (False, False, False)),
        ('lock_rotation', 'protectflag', 'B', ((8, 16, 32), False), (False, False, False)),
        ('lock_rotation_w', 'protectflag', 'b', (512, False), False),
        ('lock_rotations_4d', 'protectflag', 'b', (1024, False), True),
        ('lock_scale', 'protectflag', 'B', ((64, 128, 256), False), (False, False, False)),
        ('color.palette', 'color.palette_index', 'e', (0, {-1: 'CUSTOM', 0: 'DEFAULT', 1: 'THEME01', 2: 'THEME02', 3: 'THEME03', 4: 'THEME04', 5: 'THEME05', 6: 'THEME06', 7: 'THEME07', 8: 'THEME08', 9: 'THEME09', 10: 'THEME10', 11: 'THEME11', 12: 'THEME12', 13: 'THEME13', 14: 'THEME14', 15: 'THEME15', 16: 'THEME16', 17: 'THEME17', 18: 'THEME18', 19: 'THEME19', 20: 'THEME20'}), 'DEFAULT'),
    ),
    'PROBE/*': (
        ('show_clip', 'flag', 'b', (8, False), False),
        ('show_influence', 'flag', 'b', (2, False), True),
        ('visibility_buffer_bias', 'vis_bias', 'v', None, 1.0),
        ('visibility_bleed_bias', 'vis_bleedbias', 'v', None, 0.0),
        ('visibility_blur', 'vis_blur', 'v', None, 0.2),
        ('invert_visibility_collection', 'flag', 'b', (32, False), False),
        ('show_data', 'flag', 'b', (16, False), False),
        ('use_data_display', 'flag', 'b', (16, False), False),
        ('data_display_size', 'data_display_size', 'v', None, 0.1),
    ),
    'PROBE/PLANE': (
        ('clip_start', 'clipsta', 'v', None, 0.001),
        ('influence_distance', 'distinf', 'v', None, 0.1),
    ),
    'PROBE/SPHERE': (
        ('clip_start', 'clipsta', 'v', None, 0.8),
        ('influence_distance', 'distinf', 'v', None, 2.5),
        ('influence_type', 'attenuation_type', 'e', (0, {0: 'ELIPSOID', 1: 'BOX'}), 'ELIPSOID'),
        ('falloff', 'falloff', 'v', None, 0.2),
        ('clip_end', 'clipend', 'v', None, 20.0),
        ('use_custom_parallax', 'flag', 'b', (1, False), False),
        ('show_parallax', 'flag', 'b', (4, False), False),
        ('parallax_type', 'parallax_type', 'e', (0, {0: 'ELIPSOID', 1: 'BOX'}), 'ELIPSOID'),
        ('parallax_distance', 'distpar', 'v', None, 2.5),
    ),
    'PROBE/VOLUME': (
        ('clip_start', 'clipsta', 'v', None, 0.01),
        ('influence_distance', 'distinf', 'v', None, 0.3),
        ('intensity', 'intensity', 'v', None, 1.0),
        ('resolution_x', 'grid_resolution_x', 'v', None, 4),
        ('resolution_y', 'grid_resolution_y', 'v', None, 4),
        ('resolution_z', 'grid_resolution_z', 'v', None, 4),
        ('capture_distance', 'clipend', 'v', None, 20.0),
        ('normal_bias', 'grid_normal_bias', 'v', None, 0.3),
        ('view_bias', 'grid_view_bias', 'v', None, 0.0),
        ('facing_bias', 'grid_facing_bias', 'v', None, 0.5),
        ('bake_samples', 'grid_bake_samples', 'v', None, 2048),
        ('surface_bias', 'grid_surface_bias', 'v', None, 0.05),
        ('escape_bias', 'grid_escape_bias', 'v', None, 0.1),
        ('surfel_density', 'grid_surfel_density', 'v', None, 20),
        ('validity_threshold', 'grid_validity_threshold', 'v', None, 0.4),
        ('dilation_threshold', 'grid_dilation_threshold', 'v', None, 0.5),
        ('dilation_radius', 'grid_dilation_radius', 'v', None, 1.0),
        ('capture_world', 'grid_flag', 'b', (1, False), False),
        ('capture_indirect', 'grid_flag', 'b', (2, False), True),
        ('capture_emission', 'grid_flag', 'b', (4, False), True),
        ('clamp_direct', 'grid_clamp_direct', 'v', None, 0.0),
        ('clamp_indirect', 'grid_clamp_indirect', 'v', None, 10.0),
    ),
    'SCENE': (
        ('frame_step', 'r.frame_step', 'v', None, 1),
        ('use_preview_range', 'r.flag', 'b', (1, False), False),
        ('frame_preview_start', 'r.psfra', 'v', None, 0),
        ('frame_preview_end', 'r.pefra', 'v', None, 0),
        ('show_subframe', 'r.flag', 'b', (8, False), False),
        ('sync_mode', 'audio.flag', 'e', (2, {0: 'NONE', 2: 'AUDIO_SYNC'}), None),
        ('gravity', 'physics_settings.gravity', 'v', None, (0.0, 0.0, -9.81)),
        ('use_gravity', 'physics_settings.flag', 'b', (1, False), True),
        ('use_audio_scrub', 'audio.flag', 'b', (4, False), False),
        ('audio_doppler_speed', 'audio.speed_of_sound', 'v', None, 343.3),
        ('audio_doppler_factor', 'audio.doppler_factor', 'v', None, 1.0),
        ('audio_distance_model', 'audio.distance_model', 'e', (0, {0: 'NONE', 1: 'INVERSE', 2: 'INVERSE_CLAMPED', 3: 'LINEAR', 4: 'LINEAR_CLAMPED', 5: 'EXPONENT', 6: 'EXPONENT_CLAMPED'}), 'INVERSE_CLAMPED'),
        ('audio_volume', 'audio.volume', 'v', None, 1.0),
        ('render.resolution_percentage', 'r.size', 'v', None, 100),
        ('render.preview_pixel_size', 'r.preview_pixel_size', 'e', (0, {0: 'AUTO', 1: '1', 2: '2', 4: '4', 8: '8'}), 'AUTO'),
        ('render.pixel_aspect_x', 'r.xasp', 'v', None, 1.0),
        ('render.pixel_aspect_y', 'r.yasp', 'v', None, 1.0),
        ('render.ppm_factor', 'r.ppm_factor', 'v', None, 72.0),
        ('render.ppm_base', 'r.ppm_base', 'v', None, 0.0254),
        ('render.frame_map_old', 'r.framapto', 'v', None, 100),
        ('render.frame_map_new', 'r.images', 'v', None, 100),
        ('render.dither_intensity', 'r.dither_intensity', 'v', None, 1.0),
        ('render.filter_size', 'r.gauss', 'v', None, 1.5),
        ('render.film_transparent', 'r.alphamode', 'b', (1, False), False),
        ('render.use_freestyle', 'r.mode', 'b', (33554432, False), False),
        ('render.threads_mode', 'r.mode', 'e', (524288, {0: 'AUTO', 524288: 'FIXED'}), 'AUTO'),
        ('render.use_motion_blur', 'r.mode', 'b', (16384, False), False),
        ('render.motion_blur_shutter', 'r.blurfac', 'v', None, 0.5),
        ('render.motion_blur_position', 'r.motion_blur_position', 'e', (0, {0: 'CENTER', 1: 'START', 2: 'END'}), 'CENTER'),
        ('render.hair_type', 'r.hair_type', 'e', (0, {0: 'STRAND', 1: 'STRIP', 2: 'CYLINDER'}), 'STRAND'),
        ('render.hair_subdiv', 'r.hair_subdiv', 'v', None, 0),
        ('render.use_high_quality_normals', 'r.perf_flag', 'b', (1, False), False),
        ('render.use_border', 'r.mode', 'b', (512, False), False),
        ('render.border_min_y', 'r.border.ymin', 'v', None, 0.0),
        ('render.border_max_x', 'r.border.xmax', 'v', None, 1.0),
        ('render.border_max_y', 'r.border.ymax', 'v', None, 1.0),
        ('render.use_crop_to_border', 'r.mode', 'b', (2048, False), False),
        ('render.use_placeholder', 'r.mode', 'b', (8388608, False), False),
        ('render.use_overwrite', 'r.mode', 'b', (4194304, True), True),
        ('render.use_compositing', 'r.scemode', 'b', (64, False), True),
        ('render.use_sequencer', 'r.scemode', 'b', (1, False), True),
        ('render.use_file_extension', 'r.scemode', 'b', (16, False), True),
        ('render.use_lock_interface', 'r.use_lock_interface', 'b', (1, False), False),
        ('render.use_render_cache', 'r.scemode', 'b', (1048576, False), False),
        ('render.use_stamp_time', 'r.stamp', 'b', (1, False), True),
        ('render.use_stamp_date', 'r.stamp', 'b', (4, False), True),
        ('render.use_stamp_frame', 'r.stamp', 'b', (2, False), True),
        ('render.use_stamp_frame_range', 'r.stamp', 'b', (32768, False), False),
        ('render.use_stamp_camera', 'r.stamp', 'b', (8, False), True),
        ('render.use_stamp_lens', 'r.stamp', 'b', (2048, False), False),
        ('render.use_stamp_scene', 'r.stamp', 'b', (16, False), True),
        ('render.use_stamp_note', 'r.stamp', 'b', (32, False), False),
        ('render.use_stamp_marker', 'r.stamp', 'b', (128, False), False),
        ('render.use_stamp_filename', 'r.stamp', 'b', (256, False), True),
        ('render.use_stamp_sequencer_strip', 'r.stamp', 'b', (512, False), False),
        ('render.use_stamp_render_time', 'r.stamp', 'b', (1024, False), True),
        ('render.stamp_note_text', 'r.stamp_udata', 's', None, ''),
        ('render.use_stamp', 'r.stamp', 'b', (64, False), False),
        ('render.use_stamp_labels', 'r.stamp', 'b', (16384, True), True),
        ('render.metadata_input', 'r.stamp', 'e', (4096, {0: 'SCENE', 4096: 'STRIPS'}), 'SCENE'),
        ('render.use_stamp_memory', 'r.stamp', 'b', (8192, False), None),
        ('render.use_stamp_hostname', 'r.stamp', 'b', (65536, False), False),
        ('render.stamp_font_size', 'r.stamp_font_id', 'v', None, 12),
        ('render.stamp_foreground', 'r.fg_stamp', 'v', None, (0.8, 0.8, 0.8, 1.0)),
        ('render.stamp_background', 'r.bg_stamp', 'v', None, (0.0, 0.0, 0.0, 0.25)),
        ('render.sequencer_gl_preview', 'r.seq_prev_type', 'e', (0, {2: 'WIREFRAME', 3: 'SOLID', 4: 'MATERIAL', 6: 'RENDERED'}), 'SOLID'),
        ('render.use_sequencer_override_scene_strip', 'r.seq_flag', 'b', (32, False), False),
        ('render.use_single_layer', 'r.scemode', 'b', (512, False), False),
        ('render.use_multiview', 'r.scemode', 'b', (2097152, False), False),
        ('render.views_format', 'r.views_format', 'e', (0, {0: 'STEREO_3D', 1: 'MULTIVIEW'}), 'STEREO_3D'),
        ('render.use_simplify', 'r.mode', 'b', (16777216, False), False),
        ('render.simplify_subdivision', 'r.simplify_subsurf', 'v', None, 6),
        ('render.simplify_child_particles', 'r.simplify_particles', 'v', None, 1.0),
        ('render.simplify_subdivision_render', 'r.simplify_subsurf_render', 'v', None, None),
        ('render.simplify_child_particles_render', 'r.simplify_particles_render', 'v', None, None),
        ('render.simplify_volumes', 'r.simplify_volumes', 'v', None, 1.0),
        ('render.use_simplify_normals', 'r.mode', 'b', (2, False), False),
        ('render.simplify_gpencil', 'r.simplify_gpencil', 'b', (1, False), False),
        ('render.simplify_gpencil_onplay', 'r.simplify_gpencil', 'b', (2, False), False),
        ('render.simplify_gpencil_antialiasing', 'r.simplify_gpencil', 'b', (256, True), True),
        ('render.simplify_gpencil_view_fill', 'r.simplify_gpencil', 'b', (4, True), True),
        ('render.simplify_gpencil_modifier', 'r.simplify_gpencil', 'b', (8, True), True),
        ('render.simplify_gpencil_shader_fx', 'r.simplify_gpencil', 'b', (32, True), True),
        ('render.simplify_gpencil_tint', 'r.simplify_gpencil', 'b', (128, True), True),
        ('render.use_persistent_data', 'r.mode', 'b', (67108864, False), False),
        ('render.line_thickness_mode', 'r.line_thickness_mode', 'e', (0, {1: 'ABSOLUTE', 2: 'RELATIVE'}), 'ABSOLUTE'),
        ('render.line_thickness', 'r.unit_line_thickness', 'v', None, 1.0),
        ('render.compositor_device', 'r.compositor_device', 'e', (0, {0: 'CPU', 1: 'GPU'}), 'CPU'),
        ('render.compositor_precision', 'r.compositor_precision', 'e', (0, {0: 'AUTO', 1: 'FULL'}), 'AUTO'),
        ('render.compositor_denoise_device', 'r.compositor_denoise_device', 'e', (0, {0: 'AUTO', 1: 'CPU', 2: 'GPU'}), 'AUTO'),
        ('render.compositor_denoise_preview_quality', 'r.compositor_denoise_preview_quality', 'e', (0, {0: 'HIGH', 1: 'BALANCED', 2: 'FAST'}), 'BALANCED'),
        ('render.compositor_denoise_final_quality', 'r.compositor_denoise_final_quality', 'e', (0, {0: 'HIGH', 1: 'BALANCED', 2: 'FAST'}), 'HIGH'),
        ('render.image_settings.media_type', 'r.im_format.imtype', 'e', (0, {0: 'IMAGE', 1: 'IMAGE', 4: 'IMAGE', 14: 'IMAGE', 17: 'IMAGE', 20: 'IMAGE', 21: 'IMAGE', 22: 'IMAGE', 23: 'IMAGE', 24: 'VIDEO', 26: 'IMAGE', 27: 'IMAGE', 28: 'MULTI_LAYER_IMAGE', 30: 'IMAGE', 35: 'IMAGE'}), 'IMAGE'),
        ('render.image_settings.file_format', 'r.im_format.imtype', 'e', (63, {0: 'TARGA', 1: 'IRIS', 4: 'JPEG', 14: 'TARGA_RAW', 17: 'PNG', 20: 'BMP', 21: 'HDR', 22: 'TIFF', 23: 'OPEN_EXR', 24: 'FFMPEG', 26: 'CINEON', 27: 'DPX', 28: 'OPEN_EXR_MULTILAYER', 30: 'JPEG2000', 35: 'WEBP'}), 'PNG'),
        ('render.image_settings.color_mode', 'r.im_format.planes', 'e', (0, {8: 'BW', 24: 'RGB', 32: 'RGBA'}), 'RGBA'),
        ('render.image_settings.color_depth', 'r.im_format.depth', 'e', (0, {1: '8', 2: '8', 4: '10', 8: '12', 16: '16', 64: '32'}), None),
        ('render.image_settings.quality', 'r.im_format.quality', 'v', None, 90),
        ('render.image_settings.compression', 'r.im_format.compress', 'v', None, 15),
        ('render.image_settings.use_preview', 'r.im_format.flag', 'b', (2, False), False),
        ('render.image_settings.exr_codec', 'r.im_format.exr_codec', 'e', (0, {0: 'NONE', 1: 'PXR24', 2: 'ZIP', 3: 'PIZ', 4: 'RLE', 5: 'ZIPS', 8: 'DWAA', 9: 'DWAB'}), None),
        ('render.image_settings.use_jpeg2k_ycc', 'r.im_format.jp2_flag', 'b', (1, False), False),
        ('render.image_settings.use_jpeg2k_cinema_preset', 'r.im_format.jp2_flag', 'b', (2, False), False),
        ('render.image_settings.use_jpeg2k_cinema_48', 'r.im_format.jp2_flag', 'b', (4, False), False),
        ('render.image_settings.jpeg2k_codec', 'r.im_format.jp2_codec', 'e', (0, {0: 'JP2', 1: 'J2K'}), 'JP2'),
        ('render.image_settings.tiff_codec', 'r.im_format.tiff_codec', 'e', (0, {0: 'DEFLATE', 1: 'LZW', 2: 'PACKBITS', 3: 'NONE'}), 'DEFLATE'),
        ('render.image_settings.use_cineon_log', 'r.im_format.cineon_flag', 'b', (1, False), False),
        ('render.image_settings.cineon_black', 'r.im_format.cineon_black', 'v', None, 0),
        ('render.image_settings.cineon_white', 'r.im_format.cineon_white', 'v', None, 0),
        ('render.image_settings.cineon_gamma', 'r.im_format.cineon_gamma', 'v', None, 0.0),
        ('render.image_settings.views_format', 'r.im_format.views_format', 'e', (0, {0: 'INDIVIDUAL', 1: 'STEREO_3D'}), 'INDIVIDUAL'),
        ('render.image_settings.color_management', 'r.im_format.color_management', 'e', (0, {0: 'FOLLOW_SCENE', 1: 'OVERRIDE'}), 'FOLLOW_SCENE'),
        ('view_settings.look', 'view_settings.look', 's', None, 'None'),
        ('view_settings.view_transform', 'view_settings.view_transform', 's', None, None),
        ('view_settings.exposure', 'view_settings.exposure', 'v', None, 0.0),
        ('view_settings.gamma', 'view_settings.gamma', 'v', None, 1.0),
        ('view_settings.use_curve_mapping', 'view_settings.flag', 'b', (1, False), False),
        ('view_settings.white_balance_temperature', 'view_settings.temperature', 'v', None, None),
        ('view_settings.white_balance_tint', 'view_settings.tint', 'v', None, None),
        ('display_settings.display_device', 'display_settings.display_device', 's', None, 'sRGB'),
        ('display_settings.emulation', 'display_settings.emulation', 'e', (0, {0: 'AUTO', 1: 'OFF'}), 'AUTO'),
        ('unit_settings.system', 'unit.system', 'e', (0, {0: 'NONE', 1: 'METRIC', 2: 'IMPERIAL'}), 'METRIC'),
        ('unit_settings.system_rotation', 'unit.system_rotation', 'e', (0, {0: 'DEGREES', 2: 'RADIANS'}), 'DEGREES'),
        ('unit_settings.scale_length', 'unit.scale_length', 'v', None, 1.0),
        ('unit_settings.use_separate', 'unit.flag', 'b', (1, False), False),
        ('unit_settings.length_unit', 'unit.length_unit', 'e', (0, {0: 'KILOMETERS', 3: 'METERS', 5: 'CENTIMETERS', 6: 'MILLIMETERS', 7: 'MICROMETERS', 255: 'ADAPTIVE'}), 'METERS'),
        ('unit_settings.mass_unit', 'unit.mass_unit', 'e', (0, {0: 'TONNES', 2: 'KILOGRAMS', 5: 'GRAMS', 6: 'MILLIGRAMS', 255: 'ADAPTIVE'}), 'KILOGRAMS'),
        ('unit_settings.time_unit', 'unit.time_unit', 'e', (0, {0: 'DAYS', 1: 'HOURS', 2: 'MINUTES', 3: 'SECONDS', 4: 'MILLISECONDS', 5: 'MICROSECONDS', 255: 'ADAPTIVE'}), 'SECONDS'),
        ('unit_settings.temperature_unit', 'unit.temperature_unit', 'e', (0, {0: 'KELVIN', 1: 'CELSIUS', 255: 'ADAPTIVE'}), 'KELVIN'),
        ('eevee.gi_diffuse_bounces', 'eevee.gi_diffuse_bounces', 'v', None, 3),
        ('eevee.gi_cubemap_resolution', 'eevee.gi_cubemap_resolution', 'e', (0, {128: '128', 256: '256', 512: '512', 1024: '1024', 2048: '2048', 4096: '4096'}), '512'),
        ('eevee.gi_visibility_resolution', 'eevee.gi_visibility_resolution', 'e', (0, {8: '8', 16: '16', 32: '32', 64: '64'}), '32'),
        ('eevee.gi_glossy_clamp', 'eevee.gi_glossy_clamp', 'v', None, 0.0),
        ('eevee.gi_irradiance_pool_size', 'eevee.gi_irradiance_pool_size', 'e', (0, {16: '16', 32: '32', 64: '64', 128: '128', 256: '256', 512: '512', 1024: '1024'}), '16'),
        ('eevee.taa_samples', 'eevee.taa_samples', 'v', None, 16),
        ('eevee.taa_render_samples', 'eevee.taa_render_samples', 'v', None, 64),
        ('eevee.use_taa_reprojection', 'eevee.flag', 'b', (2048, False), True),
        ('eevee.ray_tracing_method', 'eevee.ray_tracing_method', 'e', (0, {0: 'PROBE', 1: 'SCREEN'}), 'SCREEN'),
        ('eevee.use_shadow_jitter_viewport', 'eevee.flag', 'b', (67108864, False), False),
        ('eevee.clamp_surface_direct', 'eevee.clamp_surface_direct', 'v', None, 0.0),
        ('eevee.clamp_surface_indirect', 'eevee.clamp_surface_indirect', 'v', None, 10.0),
        ('eevee.clamp_volume_direct', 'eevee.clamp_volume_direct', 'v', None, 0.0),
        ('eevee.clamp_volume_indirect', 'eevee.clamp_volume_indirect', 'v', None, 0.0),
        ('eevee.volumetric_start', 'eevee.volumetric_start', 'v', None, 0.1),
        ('eevee.volumetric_end', 'eevee.volumetric_end', 'v', None, 100.0),
        ('eevee.volumetric_tile_size', 'eevee.volumetric_tile_size', 'e', (0, {1: '1', 2: '2', 4: '4', 8: '8', 16: '16'}), '8'),
        ('eevee.volumetric_samples', 'eevee.volumetric_samples', 'v', None, 64),
        ('eevee.volumetric_sample_distribution', 'eevee.volumetric_sample_distribution', 'v', None, 0.8),
        ('eevee.volumetric_ray_depth', 'eevee.volumetric_ray_depth', 'v', None, 16),
        ('eevee.volumetric_light_clamp', 'eevee.volumetric_light_clamp', 'v', None, 0.0),
        ('eevee.use_volumetric_shadows', 'eevee.flag', 'b', (4, False), False),
        ('eevee.volumetric_shadow_samples', 'eevee.volumetric_shadow_samples', 'v', None, 16),
        ('eevee.use_volume_custom_range', 'eevee.flag', 'b', (134217728, False), None),
        ('eevee.fast_gi_thickness_near', 'eevee.fast_gi_thickness_near', 'v', None, 0.25),
        ('eevee.fast_gi_thickness_far', 'eevee.fast_gi_thickness_far', 'v', None, 0.7853982),
        ('eevee.fast_gi_quality', 'eevee.gtao_quality', 'v', None, 0.25),
        ('eevee.fast_gi_step_count', 'eevee.fast_gi_step_count', 'v', None, 8),
        ('eevee.fast_gi_ray_count', 'eevee.fast_gi_ray_count', 'v', None, 2),
        ('eevee.fast_gi_method', 'eevee.fast_gi_method', 'e', (0, {0: 'GLOBAL_ILLUMINATION', 1: 'AMBIENT_OCCLUSION_ONLY'}), 'GLOBAL_ILLUMINATION'),
        ('eevee.fast_gi_distance', 'eevee.fast_gi_distance', 'v', None, 0.0),
        ('eevee.fast_gi_bias', 'eevee.gtao_focus', 'v', None, 0.05),
        ('eevee.fast_gi_resolution', 'eevee.gtao_resolution', 'e', (0, {1: '1', 2: '2', 4: '4', 8: '8', 16: '16'}), '2'),
        ('eevee.bokeh_max_size', 'eevee.bokeh_max_size', 'v', None, 100.0),
        ('eevee.bokeh_threshold', 'eevee.bokeh_threshold', 'v', None, 1.0),
        ('eevee.bokeh_neighbor_max', 'eevee.bokeh_neighbor_max', 'v', None, 10.0),
        ('eevee.use_bokeh_jittered', 'eevee.flag', 'b', (8388608, False), False),
        ('eevee.bokeh_overblur', 'eevee.bokeh_overblur', 'v', None, 5.0),
        ('eevee.motion_blur_depth_scale', 'eevee.motion_blur_depth_scale', 'v', None, 100.0),
        ('eevee.motion_blur_max', 'eevee.motion_blur_max', 'v', None, 32),
        ('eevee.motion_blur_steps', 'eevee.motion_blur_steps', 'v', None, 1),
        ('eevee.use_shadows', 'eevee.flag', 'b', (16777216, False), None),
        ('eevee.shadow_pool_size', 'eevee.shadow_pool_size', 'e', (0, {16: '16', 32: '32', 64: '64', 128: '128', 256: '256', 512: '512', 1024: '1024'}), '512'),
        ('eevee.shadow_ray_count', 'eevee.shadow_ray_count', 'v', None, 1),
        ('eevee.shadow_step_count', 'eevee.shadow_step_count', 'v', None, 6),
        ('eevee.light_threshold', 'eevee.light_threshold', 'v', None, 0.01),
        ('eevee.use_overscan', 'eevee.flag', 'b', (2097152, False), False),
        ('eevee.overscan_size', 'eevee.overscan', 'v', None, 3.0),
        ('eevee.use_raytracing', 'eevee.flag', 'b', (16384, False), False),
        ('eevee.shadow_resolution_scale', 'eevee.shadow_resolution_scale', 'v', None, 1.0),
        ('render.border_min_x', 'r.border.xmin', 'v', None, 0.0),
    ),
    'SOFTBODY': (
        ('friction', 'soft.mediafrict', 'v', None, 0.5),
        ('mass', 'soft.nodemass', 'v', None, 1.0),
        ('vertex_group_mass', 'soft.namedVG_Mass', 's', None, ''),
        ('gravity', 'soft.grav', 'v', None, 9.8),
        ('speed', 'soft.physics_speed', 'v', None, 1.0),
        ('vertex_group_goal', 'soft.vertgroup', 'g', None, ''),
        ('goal_min', 'soft.mingoal', 'v', None, 0.0),
        ('goal_max', 'soft.maxgoal', 'v', None, 1.0),
        ('goal_default', 'soft.defgoal', 'v', None, 0.7),
        ('goal_spring', 'soft.goalspring', 'v', None, 0.5),
        ('goal_friction', 'soft.goalfrict', 'v', None, 0.0),
        ('pull', 'soft.inspring', 'v', None, 0.5),
        ('push', 'soft.inpush', 'v', None, 0.5),
        ('damping', 'soft.infrict', 'v', None, 0.5),
        ('spring_length', 'soft.springpreload', 'v', None, 0),
        ('aero', 'soft.aeroedge', 'v', None, 0),
        ('plastic', 'soft.plastic', 'v', None, 0),
        ('bend', 'soft.secondspring', 'v', None, 0.0),
        ('shear', 'soft.shearstiff', 'v', None, 1.0),
        ('vertex_group_spring', 'soft.namedVG_Spring_K', 's', None, ''),
        ('collision_type', 'soft.sbc_mode', 'e', (0, {0: 'MANUAL', 1: 'AVERAGE', 2: 'MINIMAL', 3: 'MAXIMAL', 4: 'MINMAX'}), 'AVERAGE'),
        ('ball_size', 'soft.colball', 'v', None, 0.49),
        ('ball_stiff', 'soft.ballstiff', 'v', None, 1.0),
        ('ball_damp', 'soft.balldamp', 'v', None, 0.5),
        ('error_threshold', 'soft.rklimit', 'v', None, 0.1),
        ('step_min', 'soft.minloops', 'v', None, 10),
        ('step_max', 'soft.maxloops', 'v', None, 300),
        ('choke', 'soft.choke', 'v', None, 3),
        ('fuzzy', 'soft.fuzzyness', 'v', None, None),
        ('use_auto_step', 'soft.solverflags', 'b', (2, False), True),
        ('use_diagnose', 'soft.solverflags', 'b', (1, False), False),
        ('use_estimate_matrix', 'soft.solverflags', 'b', (4, False), False),
        ('location_mass_center', 'soft.lcom', 'v', None, (0.0, 0.0, 0.0)),
        ('use_goal', 'softflag', 'b', (2, False), True),
        ('use_edges', 'softflag', 'b', (4, False), True),
        ('use_stiff_quads', 'softflag', 'b', (8, False), False),
        ('use_edge_collision', 'softflag', 'b', (2048, False), False),
        ('use_face_collision', 'softflag', 'b', (1024, False), False),
        ('aerodynamics_type', 'softflag', 'e', (16384, {0: 'SIMPLE', 16384: 'LIFT_FORCE'}), 'SIMPLE'),
        ('use_self_collision', 'softflag', 'b', (512, False), False),
        ('collision_collection', 'soft.collision_group', 'r', None, None),
        ('effector_weights.apply_to_hair_growing', 'soft.effector_weights.flag', 'b', (1, False), False),
        ('effector_weights.collection', 'soft.effector_weights.group', 'r', None, None),
        ('effector_weights.gravity', 'soft.effector_weights.global_gravity', 'v', None, 1.0),
        ('effector_weights.all', 'soft.effector_weights.weight.0', 'v', None, 1.0),
        ('effector_weights.force', 'soft.effector_weights.weight.1', 'v', None, 1.0),
        ('effector_weights.vortex', 'soft.effector_weights.weight.2', 'v', None, 1.0),
        ('effector_weights.magnetic', 'soft.effector_weights.weight.3', 'v', None, 1.0),
        ('effector_weights.wind', 'soft.effector_weights.weight.4', 'v', None, 1.0),
        ('effector_weights.curve_guide', 'soft.effector_weights.weight.5', 'v', None, 1.0),
        ('effector_weights.texture', 'soft.effector_weights.weight.6', 'v', None, 1.0),
        ('effector_weights.harmonic', 'soft.effector_weights.weight.7', 'v', None, 1.0),
        ('effector_weights.charge', 'soft.effector_weights.weight.8', 'v', None, 1.0),
        ('effector_weights.lennardjones', 'soft.effector_weights.weight.9', 'v', None, 1.0),
        ('effector_weights.boid', 'soft.effector_weights.weight.10', 'v', None, 1.0),
        ('effector_weights.turbulence', 'soft.effector_weights.weight.11', 'v', None, 1.0),
        ('effector_weights.drag', 'soft.effector_weights.weight.12', 'v', None, 1.0),
        ('effector_weights.smokeflow', 'soft.effector_weights.weight.13', 'v', None, 1.0),
    ),
    'SPEAKER': (
        ('muted', 'flag', 'b', (2, False), False),
        ('volume_max', 'volume_max', 'v', None, 1.0),
        ('volume_min', 'volume_min', 'v', None, 0.0),
        ('distance_reference', 'distance_reference', 'v', None, 1.0),
        ('attenuation', 'attenuation', 'v', None, 1.0),
        ('cone_angle_outer', 'cone_angle_outer', 'v', None, 360.0),
        ('cone_angle_inner', 'cone_angle_inner', 'v', None, 360.0),
        ('cone_volume_outer', 'cone_volume_outer', 'v', None, 1.0),
        ('volume', 'volume', 'v', None, 1.0),
        ('pitch', 'pitch', 'v', None, 1.0),
    ),
    'SPLINE': (
        ('tilt_interpolation', 'tilt_interp', 'e', (0, {0: 'LINEAR', 1: 'CARDINAL', 2: 'BSPLINE', 3: 'EASE'}), 'LINEAR'),
        ('radius_interpolation', 'radius_interp', 'e', (0, {0: 'LINEAR', 1: 'CARDINAL', 2: 'BSPLINE', 3: 'EASE'}), 'LINEAR'),
        ('order_u', 'orderu', 'v', None, 4),
        ('order_v', 'orderv', 'v', None, 4),
        ('resolution_u', 'resolu', 'v', None, 12),
        ('resolution_v', 'resolv', 'v', None, 12),
        ('use_cyclic_u', 'flagu', 'b', (1, False), False),
        ('use_cyclic_v', 'flagv', 'b', (1, False), False),
        ('use_endpoint_u', 'flagu', 'b', (2, False), False),
        ('use_endpoint_v', 'flagv', 'b', (2, False), False),
        ('use_bezier_u', 'flagu', 'b', (4, False), False),
        ('use_bezier_v', 'flagv', 'b', (4, False), False),
        ('use_smooth', 'flag', 'b', (1, False), True),
        ('hide', 'hide', 'b', (1, False), False),
    ),
    'STRIP': (
        ('extrapolation', 'extendmode', 'e', (0, {0: 'HOLD', 1: 'HOLD_FORWARD', 2: 'NOTHING'}), 'HOLD'),
        ('blend_type', 'blendmode', 'e', (0, {0: 'REPLACE', 1: 'ADD', 2: 'SUBTRACT', 3: 'MULTIPLY', 4: 'COMBINE'}), 'REPLACE'),
        ('frame_start_raw', 'start', 'v', None, 1.0),
        ('frame_end_raw', 'end', 'v', None, 11.0),
        ('blend_in', 'blendin', 'v', None, 0.0),
        ('blend_out', 'blendout', 'v', None, 0.0),
        ('use_auto_blend', 'flag', 'b', (1024, False), False),
        ('use_animated_influence', 'flag', 'b', (32, False), False),
        ('use_animated_time', 'flag', 'b', (64, False), False),
        ('use_animated_time_cyclic', 'flag', 'b', (128, False), False),
        ('mute', 'flag', 'b', (4096, False), False),
        ('use_reverse', 'flag', 'b', (2048, False), False),
        ('use_sync_length', 'flag', 'b', (512, False), True),
    ),
    'TEXTURE/*': (
        ('use_clamp', 'flag', 'b', (1024, True), False),
        ('use_color_ramp', 'flag', 'b', (1, False), False),
        ('intensity', 'bright', 'v', None, 1.0),
        ('contrast', 'contrast', 'v', None, 1.0),
        ('saturation', 'saturation', 'v', None, 1.0),
        ('factor_red', 'rfac', 'v', None, 1.0),
        ('factor_green', 'gfac', 'v', None, 1.0),
        ('factor_blue', 'bfac', 'v', None, 1.0),
        ('use_preview_alpha', 'flag', 'b', (32, False), False),
    ),
    'TEXTURE/BLEND': (
        ('progression', 'stype', 'e', (0, {0: 'LINEAR', 1: 'QUADRATIC', 2: 'EASING', 3: 'DIAGONAL', 4: 'SPHERICAL', 5: 'QUADRATIC_SPHERE', 6: 'RADIAL'}), 'LINEAR'),
        ('use_flip_axis', 'flag', 'e', (2, {0: 'HORIZONTAL', 2: 'VERTICAL'}), 'HORIZONTAL'),
    ),
    'TEXTURE/CLOUDS': (
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('noise_depth', 'noisedepth', 'v', None, 2),
        ('noise_basis', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('noise_type', 'noisetype', 'e', (0, {0: 'SOFT_NOISE', 1: 'HARD_NOISE'}), 'SOFT_NOISE'),
        ('cloud_type', 'stype', 'e', (0, {0: 'GRAYSCALE', 1: 'COLOR'}), 'GRAYSCALE'),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'TEXTURE/DISTORTED_NOISE': (
        ('distortion', 'dist_amount', 'v', None, 1.0),
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('noise_basis', 'noisebasis2', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('noise_distortion', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'TEXTURE/IMAGE': (
        ('use_interpolation', 'imaflag', 'b', (1, False), True),
        ('use_flip_axis', 'imaflag', 'b', (16, False), False),
        ('use_alpha', 'imaflag', 'b', (2, False), True),
        ('use_calculate_alpha', 'imaflag', 'b', (32, False), False),
        ('invert_alpha', 'flag', 'b', (4, False), False),
        ('filter_size', 'filtersize', 'v', None, 1.0),
        ('extension', 'extend', 'e', (0, {1: 'EXTEND', 2: 'CLIP', 3: 'REPEAT', 4: 'CLIP_CUBE', 5: 'CHECKER'}), 'REPEAT'),
        ('repeat_x', 'xrepeat', 'v', None, 1),
        ('repeat_y', 'yrepeat', 'v', None, 1),
        ('use_mirror_x', 'flag', 'b', (128, False), False),
        ('use_mirror_y', 'flag', 'b', (256, False), False),
        ('use_checker_odd', 'flag', 'b', (8, False), True),
        ('use_checker_even', 'flag', 'b', (16, False), False),
        ('checker_distance', 'checkerdist', 'v', None, 0.0),
        ('crop_min_x', 'cropxmin', 'v', None, 0.0),
        ('crop_min_y', 'cropymin', 'v', None, 0.0),
        ('crop_max_x', 'cropxmax', 'v', None, 1.0),
        ('crop_max_y', 'cropymax', 'v', None, 1.0),
        ('image', 'ima', 'r', None, None),
    ),
    'TEXTURE/MAGIC': (
        ('turbulence', 'turbul', 'v', None, 5.0),
        ('noise_depth', 'noisedepth', 'v', None, 2),
    ),
    'TEXTURE/MARBLE': (
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('turbulence', 'turbul', 'v', None, 5.0),
        ('noise_depth', 'noisedepth', 'v', None, 2),
        ('noise_type', 'noisetype', 'e', (0, {0: 'SOFT_NOISE', 1: 'HARD_NOISE'}), 'SOFT_NOISE'),
        ('marble_type', 'stype', 'e', (0, {0: 'SOFT', 1: 'SHARP', 2: 'SHARPER'}), 'SOFT'),
        ('noise_basis', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('noise_basis_2', 'noisebasis2', 'e', (0, {0: 'SIN', 1: 'SAW', 2: 'TRI'}), 'SIN'),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'TEXTURE/MUSGRAVE': (
        ('musgrave_type', 'stype', 'e', (0, {0: 'MULTIFRACTAL', 1: 'RIDGED_MULTIFRACTAL', 2: 'HYBRID_MULTIFRACTAL', 3: 'FBM', 4: 'HETERO_TERRAIN'}), 'MULTIFRACTAL'),
        ('dimension_max', 'mg_H', 'v', None, 1.0),
        ('lacunarity', 'mg_lacunarity', 'v', None, 2.0),
        ('octaves', 'mg_octaves', 'v', None, 2.0),
        ('offset', 'mg_offset', 'v', None, 1.0),
        ('gain', 'mg_gain', 'v', None, 1.0),
        ('noise_intensity', 'ns_outscale', 'v', None, 1.0),
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('noise_basis', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'TEXTURE/STUCCI': (
        ('turbulence', 'turbul', 'v', None, 5.0),
        ('noise_basis', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('noise_type', 'noisetype', 'e', (0, {0: 'SOFT_NOISE', 1: 'HARD_NOISE'}), 'SOFT_NOISE'),
        ('stucci_type', 'stype', 'e', (0, {0: 'PLASTIC', 1: 'WALL_IN', 2: 'WALL_OUT'}), 'PLASTIC'),
    ),
    'TEXTURE/VORONOI': (
        ('weight_1', 'vn_w1', 'v', None, 1.0),
        ('weight_2', 'vn_w2', 'v', None, 0.0),
        ('weight_3', 'vn_w3', 'v', None, 0.0),
        ('weight_4', 'vn_w4', 'v', None, 0.0),
        ('minkovsky_exponent', 'vn_mexp', 'v', None, 2.5),
        ('distance_metric', 'vn_distm', 'e', (0, {0: 'DISTANCE', 1: 'DISTANCE_SQUARED', 2: 'MANHATTAN', 3: 'CHEBYCHEV', 4: 'MINKOVSKY_HALF', 5: 'MINKOVSKY_FOUR', 6: 'MINKOVSKY'}), 'DISTANCE'),
        ('color_mode', 'vn_coltype', 'e', (0, {0: 'INTENSITY', 1: 'POSITION', 2: 'POSITION_OUTLINE', 3: 'POSITION_OUTLINE_INTENSITY'}), 'INTENSITY'),
        ('noise_intensity', 'ns_outscale', 'v', None, 1.0),
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'TEXTURE/WOOD': (
        ('noise_scale', 'noisesize', 'v', None, 0.25),
        ('turbulence', 'turbul', 'v', None, 5.0),
        ('noise_basis', 'noisebasis', 'e', (0, {0: 'BLENDER_ORIGINAL', 1: 'ORIGINAL_PERLIN', 2: 'IMPROVED_PERLIN', 3: 'VORONOI_F1', 4: 'VORONOI_F2', 5: 'VORONOI_F3', 6: 'VORONOI_F4', 7: 'VORONOI_F2_F1', 8: 'VORONOI_CRACKLE', 14: 'CELL_NOISE'}), 'BLENDER_ORIGINAL'),
        ('noise_type', 'noisetype', 'e', (0, {0: 'SOFT_NOISE', 1: 'HARD_NOISE'}), 'SOFT_NOISE'),
        ('wood_type', 'stype', 'e', (0, {0: 'BANDS', 1: 'RINGS', 2: 'BANDNOISE', 3: 'RINGNOISE'}), 'BANDS'),
        ('noise_basis_2', 'noisebasis2', 'e', (0, {0: 'SIN', 1: 'SAW', 2: 'TRI'}), 'SIN'),
        ('nabla', 'nabla', 'v', None, 0.025),
    ),
    'VIEWLAYER': (
        ('material_override', 'mat_override', 'r', None, None),
        ('world_override', 'world_override', 'r', None, None),
        ('samples', 'samples', 'v', None, 0),
        ('pass_alpha_threshold', 'pass_alpha_threshold', 'v', None, 0.5),
        ('use_pass_cryptomatte_object', 'cryptomatte_flag', 'b', (1, False), False),
        ('use_pass_cryptomatte_material', 'cryptomatte_flag', 'b', (2, False), False),
        ('use_pass_cryptomatte_asset', 'cryptomatte_flag', 'b', (4, False), False),
        ('pass_cryptomatte_depth', 'cryptomatte_levels', 'v', None, 6),
        ('use_pass_cryptomatte_accurate', 'cryptomatte_flag', 'b', (8, False), True),
        ('use_solid', 'layflag', 'b', (1, False), True),
        ('use_sky', 'layflag', 'b', (16, False), True),
        ('use_ao', 'layflag', 'b', (128, False), True),
        ('use_strand', 'layflag', 'b', (32, False), True),
        ('use_volumes', 'layflag', 'b', (256, False), True),
        ('use_motion_blur', 'layflag', 'b', (512, False), True),
        ('use_grease_pencil', 'layflag', 'b', (1024, False), True),
        ('use_pass_combined', 'passflag', 'b', (1, False), True),
        ('use_pass_z', 'passflag', 'b', (2, False), False),
        ('use_pass_vector', 'passflag', 'b', (512, False), False),
        ('use_pass_position', 'passflag', 'b', (128, False), False),
        ('use_pass_normal', 'passflag', 'b', (256, False), False),
        ('use_pass_uv', 'passflag', 'b', (4096, False), False),
        ('use_pass_mist', 'passflag', 'b', (16384, False), False),
        ('use_pass_object_index', 'passflag', 'b', (2048, False), False),
        ('use_pass_material_index', 'passflag', 'b', (262144, False), False),
        ('use_pass_shadow', 'passflag', 'b', (32, False), False),
        ('use_pass_ambient_occlusion', 'passflag', 'b', (64, False), False),
        ('use_pass_emit', 'passflag', 'b', (65536, False), False),
        ('use_pass_environment', 'passflag', 'b', (131072, False), False),
        ('use_pass_diffuse_direct', 'passflag', 'b', (524288, False), False),
        ('use_pass_diffuse_indirect', 'passflag', 'b', (1048576, False), False),
        ('use_pass_diffuse_color', 'passflag', 'b', (2097152, False), False),
        ('use_pass_glossy_direct', 'passflag', 'b', (4194304, False), False),
        ('use_pass_glossy_indirect', 'passflag', 'b', (8388608, False), False),
        ('use_pass_glossy_color', 'passflag', 'b', (16777216, False), False),
        ('use_pass_transmission_direct', 'passflag', 'b', (33554432, False), False),
        ('use_pass_transmission_indirect', 'passflag', 'b', (67108864, False), False),
        ('use_pass_transmission_color', 'passflag', 'b', (134217728, False), False),
        ('use_pass_subsurface_direct', 'passflag', 'b', (268435456, False), False),
        ('use_pass_subsurface_indirect', 'passflag', 'b', (536870912, False), False),
        ('use_pass_subsurface_color', 'passflag', 'b', (1073741824, False), False),
        ('use', 'flag', 'b', (1, False), True),
        ('use_freestyle', 'flag', 'b', (4, False), True),
        ('use_pass_grease_pencil', 'grease_pencil_flags', 'b', (1, False), False),
        ('eevee.use_pass_volume_direct', 'eevee.render_passes', 'b', (512, False), False),
        ('eevee.use_pass_bloom', 'eevee.render_passes', 'b', (1, False), False),
        ('eevee.use_pass_transparent', 'eevee.render_passes', 'b', (1048576, False), False),
        ('eevee.ambient_occlusion_distance', 'eevee.ambient_occlusion_distance', 'v', None, 10.0),
    ),
    'VOLUME': (
        ('is_sequence', 'is_sequence', 'b', (1, False), False),
        ('frame_start', 'frame_start', 'v', None, 1),
        ('frame_duration', 'frame_duration', 'v', None, 0),
        ('frame_offset', 'frame_offset', 'v', None, 0),
        ('sequence_mode', 'sequence_mode', 'e', (0, {0: 'CLIP', 1: 'EXTEND', 2: 'REPEAT', 3: 'PING_PONG'}), 'CLIP'),
        ('velocity_grid', 'velocity_grid', 's', None, 'velocity'),
        ('velocity_unit', 'velocity_unit', 'e', (0, {0: 'FRAME', 1: 'SECOND'}), 'FRAME'),
        ('velocity_scale', 'velocity_scale', 'v', None, 1.0),
        ('display.density', 'display.density', 'v', None, 1.0),
        ('display.wireframe_type', 'display.wireframe_type', 'e', (0, {0: 'NONE', 1: 'BOUNDS', 2: 'BOXES', 3: 'POINTS'}), 'BOXES'),
        ('display.wireframe_detail', 'display.wireframe_detail', 'e', (0, {0: 'COARSE', 1: 'FINE'}), 'COARSE'),
        ('display.interpolation_method', 'display.interpolation_method', 'e', (0, {0: 'LINEAR', 1: 'CUBIC', 2: 'CLOSEST'}), 'LINEAR'),
        ('display.use_slice', 'display.axis_slice_method', 'b', (1, False), False),
        ('display.slice_axis', 'display.slice_axis', 'e', (0, {0: 'AUTO', 1: 'X', 2: 'Y', 3: 'Z'}), 'AUTO'),
        ('display.slice_depth', 'display.slice_depth', 'v', None, 0.5),
        ('render.precision', 'render.precision', 'e', (0, {0: 'HALF', 1: 'FULL', 2: 'VARIABLE'}), 'HALF'),
        ('render.space', 'render.space', 'e', (0, {0: 'OBJECT', 1: 'WORLD'}), 'OBJECT'),
        ('render.step_size', 'render.step_size', 'v', None, 0.0),
        ('render.clipping', 'render.clipping', 'v', None, 0.001),
    ),
    'WORLD': (
        ('use_eevee_finite_volume', 'flag', 'b', (8, False), False),
        ('color', 'horr+horg+horb', 'v', None, (0.05, 0.05, 0.05)),
        ('probe_resolution', 'probe_resolution', 'e', (0, {7: '128', 8: '256', 9: '512', 10: '1024', 11: '2048', 12: '4096'}), '1024'),
        ('sun_threshold', 'sun_threshold', 'v', None, 10.0),
        ('sun_angle', 'sun_angle', 'v', None, 0.009180432),
        ('use_sun_shadow', 'flag', 'b', (16, False), True),
        ('sun_shadow_maximum_resolution', 'sun_shadow_maximum_resolution', 'v', None, 0.001),
        ('sun_shadow_filter_radius', 'sun_shadow_filter_radius', 'v', None, 1.0),
        ('use_sun_shadow_jitter', 'flag', 'b', (32, False), False),
        ('sun_shadow_jitter_overblur', 'sun_shadow_jitter_overblur', 'v', None, 10.0),
        ('mist_settings.use_mist', 'mode', 'b', (1, False), False),
        ('mist_settings.intensity', 'misi', 'v', None, 0.0),
        ('mist_settings.start', 'miststa', 'v', None, 5.0),
        ('mist_settings.depth', 'mistdist', 'v', None, 25.0),
        ('mist_settings.height', 'misthi', 'v', None, 0.0),
        ('mist_settings.falloff', 'mistype', 'e', (0, {0: 'QUADRATIC', 1: 'LINEAR', 2: 'INVERSE_QUADRATIC'}), 'QUADRATIC'),
        ('light_settings.ao_factor', 'aoenergy', 'v', None, 1.0),
        ('light_settings.distance', 'aodist', 'v', None, 10.0),
    ),
}
# END GENERATED FIELD MAPS

_FIELD_MAP_CACHE = {}


class DataRef:
    """Reference to another data-block: DNA struct name and block name."""
    __slots__ = ("cls", "name")

    def __init__(self, cls, name):
        self.cls = cls
        self.name = name

    def __repr__(self):
        return f"<{self.cls} {self.name!r}>"

    def __eq__(self, other):
        return isinstance(other, DataRef) and (
            self.cls, self.name) == (other.cls, other.name)


def data_ref(obj):
    """DataRef for a parsed data-block, or None if it is not one."""
    if obj is None or isinstance(obj, (int, float, bytes, tuple, str)):
        return None
    if safe_get(safe_get(obj, "id"), "name") is None:
        return None
    return DataRef(type(obj).__name__, obj_name(obj))


def _stored_value(struct_obj, path):
    """Raw value of a stored path (see FIELD_MAPS), None if missing."""
    if "|" in path:
        for alt in path.split("|"):
            v = _stored_value(struct_obj, alt)
            if v is not None:
                return v
        return None
    if "+" in path:
        vals = tuple(_stored_value(struct_obj, p) for p in path.split("+"))
        return None if None in vals else vals
    cur = struct_obj
    for part in path.split("."):
        if part.isdigit():
            i = int(part)
            if not isinstance(cur, (tuple, bytes)) or i >= len(cur):
                return None
            cur = cur[i]
        else:
            cur = safe_get(cur, part)
        if cur is None:
            return None
    return cur


def _same_value(a, b):
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
        return len(a) == len(b) and all(map(_same_value, a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-7)
    return a == b


def _mapped_value(raw, kind, arg):
    if kind == "r":
        return data_ref(raw)
    if kind == "s":
        return cstr(raw) if isinstance(raw, (bytes, bytearray)) else None
    raw = byte_val(raw)
    if kind == "v":
        if isinstance(raw, tuple):
            ok = all(isinstance(x, (int, float)) for x in raw)
        else:
            ok = isinstance(raw, (int, float))
        return raw if ok else None
    if isinstance(raw, float) and kind in "SO":
        return raw * arg if kind == "S" else raw + arg
    if not isinstance(raw, int):
        return None
    if kind == "S":
        return raw * arg
    if kind == "O":
        return raw + arg
    if kind == "b":
        mask, inverted = arg
        return bool(raw & mask) != inverted
    if kind == "B":
        masks, inverted = arg
        return tuple(bool(raw & m) != inverted for m in masks)
    if kind == "e":
        mask, table = arg
        return table.get(raw & mask if mask else raw)
    if kind == "E":
        return tuple(name for bit, name in sorted(arg.items()) if raw & bit)
    return None


def texture_space(data):
    """Own texture space of a mesh, curve or metaball: the base of
    "Generated" coordinates. Without one Blender computes it."""
    flag = safe_get(data, "texspace_flag", safe_get(data, "texflag"))
    if flag is None or int_val(flag) & 1:
        return []
    return [("use_auto_texspace", False)] + [
        (attr, _stored_value(data, path))
        for attr, path in (("texspace_size", "texspace_size|size"),
                           ("texspace_location", "texspace_location|loc"))
        if isinstance(_stored_value(data, path), tuple)]


def read_mapped(key, struct_obj, groups=()):
    """[(python_attribute, value)] of all settings that differ from
    Blender's defaults, for one parsed struct. A tuple of strings for an
    enum means: try these identifiers in order (renamed between versions).
    Set-type enums come back as frozenset. "groups": names of the vertex
    groups of the object, for fields that store the number of a group."""
    entries = _FIELD_MAP_CACHE.get(key)
    if entries is None:
        own = FIELD_MAPS.get(key, ())
        shared = FIELD_MAPS.get(key.split("/")[0] + "/*", ()) if "/" in key else ()
        names = {e[0] for e in own}
        entries = [e for e in shared if e[0] not in names] + list(own)
        _FIELD_MAP_CACHE[key] = entries
    out = []
    done = set()
    for attr, path, kind, arg, default in entries:
        if attr in done:
            continue
        raw = _stored_value(struct_obj, path)
        if raw is None:
            continue
        if kind == "g":
            val = (groups[raw - 1] if isinstance(raw, int)
                   and 0 < raw <= len(groups) else None)
        else:
            val = _mapped_value(raw, kind, arg)
        if val is None:
            continue
        done.add(attr)
        if default is not None and _same_value(val, default):
            continue
        out.append((attr, frozenset(val) if kind == "E" else val))
    return out


# Inputs of the Principled BSDF before and since Blender 4.0
PRINCIPLED_RENAMED = {
    "Subsurface": "Subsurface Weight", "Specular": "Specular IOR Level",
    "Transmission": "Transmission Weight", "Clearcoat": "Coat Weight",
    "Clearcoat Roughness": "Coat Roughness", "Clearcoat Normal": "Coat Normal",
    "Sheen": "Sheen Weight", "Emission": "Emission Color"}

# Helper functions for the generated script; only those in use are written.
SCRIPT_HELPERS = {
    "_cycles": '''
def _cycles(owner, group, props):
    """Settings of Cycles; enums are given by their number."""
    target = getattr(owner, group, None)
    if target is None:
        if not hasattr(bpy.context.scene, 'cycles'):
            print(f'Not set: {owner!r}.{group} (the add-on Cycles is not enabled)')
        return
    for name, value in props.items():
        prop = target.bl_rna.properties.get(name)
        if prop is None or prop.is_readonly:  # removed in this version
            continue
        if prop.type == 'ENUM':
            value = next((i.identifier for i in prop.enum_items if i.value == value), None)
            if value is None:
                continue
        try:
            setattr(target, name, value)
        except Exception as e:
            print(f'Not set: {owner!r}.{group}.{name} = {value!r} ({e})')
''',
    "_file": '''
def _file(collection, name, path, suffix='', data=None):
    """Load a font or sound from its file or from embedded base64 data."""
    import base64, os, tempfile
    temp = None
    try:
        if data:
            handle, temp = tempfile.mkstemp(suffix=suffix)
            with os.fdopen(handle, 'wb') as fh:
                fh.write(base64.b64decode(data))
        block = collection.load(temp or bpy.path.abspath(path))
        if data:
            block.pack()
            block.filepath = path
        block.name = name
        return block
    except Exception as e:
        print(f'Not loaded: {name} from {path!r} ({e})')
    finally:
        if temp:
            os.unlink(temp)
''',
    "_layers": '''
def _layers(mesh, active_uv='', render_uv='', active_color='', render_color=''):
    """Choose the active and the rendered UV map and color attribute."""
    if active_uv in mesh.uv_layers:
        mesh.uv_layers.active = mesh.uv_layers[active_uv]
    if render_uv in mesh.uv_layers:
        mesh.uv_layers[render_uv].active_render = True
    colors = mesh.color_attributes
    if active_color in colors:
        colors.active_color_name = active_color
    if render_color in colors:
        colors.render_color_index = colors.find(render_color)
''',
    "_grid": '''
def _grid(curve, rows, columns):
    """Add a grid of surface points. bpy can only create single rows, an
    operator joins them."""
    for spline in curve.splines:
        for p in spline.points:
            p.select = False
    for _ in range(rows):
        spline = curve.splines.new('NURBS')
        spline.points.add(columns - 1)
        for i, p in enumerate(spline.points):
            p.co, p.select = (i, _, 0, 1), True
    obj = bpy.data.objects.new('grid', curve)
    state = _begin(obj)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.curve.make_segment()
    bpy.ops.object.mode_set(mode='OBJECT')
    _end(obj, state)
    bpy.data.objects.remove(obj)
    return curve.splines[-1]
''',
    "_points": '''
def _points(cloud, count):
    """Give a point cloud its number of points; without the function resize()
    only Geometry Nodes can do that."""
    if hasattr(cloud, 'resize'):
        cloud.resize(count)
        return
    mesh = bpy.data.meshes.new('points')
    mesh.vertices.add(count)
    source = bpy.data.objects.new('points', mesh)
    obj = bpy.data.objects.new('cloud', cloud)
    group = bpy.data.node_groups.new('points', 'GeometryNodeTree')
    group.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    info, convert, out = (group.nodes.new(n) for n in (
        'GeometryNodeObjectInfo', 'GeometryNodeMeshToPoints', 'NodeGroupOutput'))
    info.inputs['Object'].default_value = source
    group.links.new(info.outputs['Geometry'], convert.inputs[0])
    group.links.new(convert.outputs[0], out.inputs[0])
    obj.modifiers.new('points', 'NODES').node_group = group
    state = _begin(obj)
    bpy.ops.object.modifier_apply(modifier='points')
    _end(obj, state)
    for name in ('radius', '.select_vert'):
        if name in cloud.attributes:
            cloud.attributes.remove(cloud.attributes[name])
    for obj in (obj, source):
        bpy.data.objects.remove(obj)
    bpy.data.meshes.remove(mesh)
    bpy.data.node_groups.remove(group)
''',
    "_text_boxes": '''
def _text_boxes(curve, boxes):
    """boxes: (x, y, width, height)"""
    if len(boxes) > 1:
        obj = bpy.data.objects.new('boxes', curve)
        state = _begin(obj)
        bpy.ops.object.mode_set(mode='EDIT')
        for _ in boxes[1:]:
            bpy.ops.font.textbox_add()
        bpy.ops.object.mode_set(mode='OBJECT')
        _end(obj, state)
        bpy.data.objects.remove(obj)
    for box, (x, y, width, height) in zip(curve.text_boxes, boxes):
        box.x, box.y, box.width, box.height = x, y, width, height
''',
    "_text_format": '''
def _text_format(curve, parts):
    """parts: (first character, end, styles, material index, kerning)"""
    for first, end, styles, material, kerning in parts:
        for char in curve.body_format[first:end]:
            for name in styles:
                setattr(char, name, True)
            char.material_index, char.kerning = material, kerning
''',
    "_shape_keys": '''
def _shape_keys(obj, keys, relative=True, eval_time=0.0):
    """Shape keys of a curve or lattice: (name, properties, relative key,
    values per point)"""
    for name, props, _, points in keys:
        block = obj.shape_key_add(name=name, from_mix=False)
        for p, v in zip(block.data, points):
            if len(v) > 5:
                p.handle_left, p.co, p.handle_right = v[:3], v[3:6], v[6:9]
            else:
                p.co = v[:3]
            if len(v) > 3:
                p.tilt, p.radius = v[-2:]
        _set(block, props)
    blocks = obj.data.shape_keys.key_blocks
    for name, _, base, _ in keys:
        if base:
            blocks[name].relative_key = blocks[base]
    if not relative:
        obj.data.shape_keys.use_relative = False
        obj.data.shape_keys.eval_time = eval_time
''',
    "_particles": '''
def _particles(modifier, name, settings):
    system = modifier.particle_system
    own = system.settings
    system.name = name
    if settings:
        system.settings = settings
        bpy.data.particles.remove(own)
''',
    "_field": '''
def _field(obj, props):
    """Force field; only the operator can create it."""
    if obj.field is None or obj.field.type == 'NONE':
        state = _begin(obj)
        bpy.ops.object.forcefield_toggle()
        _end(obj, state)
    _set(obj.field, props)
''',
    "_hide_bone": '''
def _hide_bone(bone):
    if 'hide' not in bone.bl_rna.properties:  # before Blender 5.0
        bone = bone.bone
    bone.hide = True
''',
    "_bone_collections": '''
def _bone_collections(armature, items):
    """items: (name, index of the parent, visible, solo, bones)"""
    if not hasattr(armature, 'collections'):  # before Blender 4.0
        return
    for old in list(armature.collections):
        armature.collections.remove(old)
    made = {}
    todo = dict(enumerate(items))
    while todo:  # parents first
        for i, (name, parent, visible, solo, bones) in list(todo.items()):
            if parent in todo:
                continue
            made[i] = c = armature.collections.new(name, parent=made.get(parent))
            c.is_visible, c.is_solo = visible, solo
            for bone in bones:
                c.assign(armature.bones[bone])
            del todo[i]
    return [made[i] for i in range(len(items))]
''',
    "_view_layer": '''
def _view_layer(layer, collections=(), hidden=(), active=None):
    """collections: (path of names, properties)"""
    for path, props in collections:
        item = layer.layer_collection
        for name in path:
            item = item.children.get(name) if item else None
        for name, value in props.items() if item else ():
            setattr(item, name, value)
    layer.update()
    for name in hidden:
        if name in layer.objects:
            bpy.data.objects[name].hide_set(True, view_layer=layer)
    if active and active in layer.objects:
        layer.objects.active = layer.objects[active]
''',
    "Matrix": "from mathutils import Matrix",
    "_set": '''
def _set(owner, props):
    """Set properties; report those this Blender version does not accept.
    A list holds alternatives (names changed between versions), and so does
    'new_name|old_name'."""
    for path, value in props.items() if owner is not None else ():
        target, error = owner, None
        *parents, attr = path.split('.')
        for name in parents:
            target = getattr(target, name, None)
        attr = next((a for a in attr.split('|') if hasattr(target, a)), attr)
        if attr == 'media_type' and not hasattr(target, attr):
            continue  # since Blender 5.0
        for v in value if isinstance(value, list) else [value]:
            try:
                setattr(target, attr, v)
                break
            except Exception as e:
                error = e
        else:
            if not _as_input(target, attr, value):
                print(f'Not set: {owner!r}.{path} = {value!r} ({error})')

def _as_input(node, attr, value):
    """Many node settings became inputs in Blender 5.0."""
    if hasattr(node, attr):
        return False
    def plain(text):
        return text.upper().replace(' ', '_').replace('-', '_')
    for s in getattr(node, 'inputs', ()):
        if not isinstance(value, str):
            if plain(s.name) in (attr.upper(), attr.upper().removeprefix('USE_')):
                try:
                    s.default_value = value
                    return True
                except TypeError:
                    pass
        elif s.type == 'MENU' and attr.upper().endswith(plain(s.name)):
            try:
                s.default_value = '?'
            except TypeError as e:  # the message lists the entries
                for name in str(e).split('not found in')[-1].split("'")[1::2]:
                    if plain(name) == value:
                        s.default_value = name
                        return True
    return False
''',
    "_new": '''
def _new(collection, *args, **kwargs):
    try:
        return collection.new(*args, **kwargs)
    except Exception as e:
        print(f'Not created: {args} {kwargs} ({e})')
''',
    "_image": '''
def _image(name, size, path='', colorspace='', alpha='', generated=None,
           suffix='.png', data=None):
    """Image from embedded base64 data or from its file; an empty one if
    neither works."""
    import base64, os, tempfile
    image = None
    try:
        if data:
            handle, temp = tempfile.mkstemp(suffix=suffix)
            with os.fdopen(handle, 'wb') as fh:
                fh.write(base64.b64decode(data))
            try:
                image = bpy.data.images.load(temp)
                image.pack()
            finally:
                os.unlink(temp)
            image.filepath_raw = path
        elif path and not generated:
            image = bpy.data.images.load(path)
    except Exception as e:
        print(f'Not loaded: image {name} ({e})')
    if image is None:
        image = bpy.data.images.new(name, *size)
        if generated:
            image.generated_type, image.generated_color = generated
        elif path:
            image.source = 'FILE'
            image.filepath = path
    image.name = name
    _set(image, {k: v for k, v in (('colorspace_settings.name', colorspace),
                                   ('alpha_mode', alpha)) if v})
''',
    "_node": '''
# Nodes that Blender 5.0 replaced
_RENAMED = {
    'CompositorNodeComposite': ('NodeGroupOutput', None),
    'CompositorNodeCurveVec': ('ShaderNodeVectorCurve', None),
    **{'CompositorNode' + n: ('ShaderNode' + n, None) for n in (
        'CombineXYZ', 'SeparateXYZ', 'Gamma', 'MapRange', 'Math', 'MixRGB', 'ValToRGB', 'Value')},
    **{f'CompositorNode{a}{c}A': (f'CompositorNode{b}Color', c) for c in ('RGB', 'HSV', 'YCC', 'YUV')
       for a, b in (('Comb', 'Combine'), ('Sep', 'Separate'))},
    **{f'ShaderNode{a}{c}': (f'ShaderNode{a}Color', c) for c in ('RGB', 'HSV')
       for a in ('Combine', 'Separate')},
}

def _node(tree, idname, name, location, props):
    if not hasattr(bpy.types, idname) or idname in _RENAMED and bpy.app.version >= (5, 0):
        idname, mode = _RENAMED.get(idname, (idname, None))
        props = {'mode': mode, **props} if mode else props
    node = _new(tree.nodes, idname)
    _set(node, {'name': name, 'location': location, **props})
    return node
''',
    "_sock": '''
def _sock(sockets, key):
    """Find a node socket by position, identifier or name;
    'old_name|new_name' if the name depends on the Blender version."""
    if isinstance(key, int):
        return sockets[key] if key < len(sockets) else None
    if isinstance(key, tuple):  # position and name; newer versions add sockets in front
        return next((s for s in sockets[key[0]:] if s.name == key[1]), _sock(sockets, key[0]))
    for name in key.split('|'):
        for s in sockets:
            if s.identifier == name:
                return s
        if name in sockets:
            return sockets[name]
''',
    "_inputs": '''
def _inputs(node, values, sockets='inputs'):
    for key, value in values.items() if node else ():
        s = _sock(getattr(node, sockets), key)
        try:
            s.default_value = value
        except Exception as e:
            print(f'Not set: {node.name}.{sockets}[{key!r}] = {value!r} ({e})')
''',
    "_items": '''
def _items(node, name, rows):
    """Fill an item list of a node with rows of (arguments of new, settings)."""
    items = next((i for i in (_get(node, n) for n in name.split('|')) if i is not None), None)
    if items is None:
        print(f'Not set: {node.name}.{name}')
        return
    try:
        while len(items) > len(rows):
            items.remove(items[-1])
        for i, (args, props) in enumerate(rows):
            if i < len(items):
                _set(items[i], dict(zip(('socket_type', 'name')[2 - len(args):], args)))
            else:
                items.new(*args)
            _set(items[i], props)
    except Exception as e:
        print(f'Not set: {node.name}.{name} ({e})')

def _get(owner, path):
    for name in path.split('.'):
        owner = getattr(owner, name, None)
    return owner
''',
    "_link": '''
def _link(tree, node_a, output, node_b, input):
    if node_a and node_b:
        a, b = _sock(node_a.outputs, output), _sock(node_b.inputs, input)
        if a and b:
            tree.links.new(a, b)
        else:
            print(f'Not linked: {node_a.name}[{output!r}] -> {node_b.name}[{input!r}]')
''',
    "_panel": '''
def _panel(tree, name, description, closed, parent=None):
    """Add a panel to the interface of a node group (since Blender 4.0)."""
    if not hasattr(tree, 'interface'):
        return None
    panel = tree.interface.new_panel(name, description=description, default_closed=closed)
    if parent:
        try:
            tree.interface.move_to_parent(panel, parent, len(parent.interface_items))
        except Exception as e:
            print(f'Not moved: panel {name!r} ({e})')
    return panel
''',
    "_compositor": '''
def _compositor(scene, use):
    """Empty compositor tree of a scene, a node group since Blender 5.0."""
    if hasattr(scene, 'node_tree'):
        scene.use_nodes = True
        tree = scene.node_tree
        scene.use_nodes = use
    else:
        tree = bpy.data.node_groups.new('Compositing', 'CompositorNodeTree')
        tree.interface.new_socket('Image', in_out='OUTPUT', socket_type='NodeSocketColor')
        scene.compositing_node_group = tree if use else None
        tree.use_fake_user = not use
    tree.nodes.clear()
    return tree
''',
    "_file_slots": '''
def _file_slots(node, slots):
    """Files of a File Output node: (path, settings, layer)"""
    if hasattr(node, 'file_output_items'):  # Blender 5.0+
        node.file_output_items.clear()
        for path, props, layer in slots:
            node.file_output_items.new('RGBA', path).save_as_render = props.get('save_as_render', True)
        return
    layers = node.format.file_format == 'OPEN_EXR_MULTILAYER'
    files = node.layer_slots if layers else node.file_slots
    files.clear()
    for path, props, layer in slots:
        files.new(layer if layers else path)
        if not layers:
            _set(files[-1], props)
''',
    "_menu": '''
def _menu(tree, index, value):
    """Default of a menu input; its entries exist once the group is linked."""
    try:
        [i for i in tree.interface.items_tree if i.item_type == 'SOCKET' and
         i.in_out == 'INPUT'][index].default_value = value
    except Exception as e:
        print(f'Not set: {tree.name} input {index} = {value!r} ({e})')
''',
    "_interface": '''
def _interface(tree, name, in_out, socket_type, default=None, props=None, panel=None):
    """Add an input or output to a node group."""
    try:
        if hasattr(tree, 'interface'):
            s = tree.interface.new_socket(name=name, in_out=in_out, socket_type=socket_type, parent=panel)
        else:  # before Blender 4.0
            s = (tree.inputs if in_out == 'INPUT' else tree.outputs).new(socket_type, name)
        _set(s, props or {})
        if default is not None:
            s.default_value = default
    except Exception as e:
        print(f'Not created: {tree.name} {in_out} {name!r} {socket_type} ({e})')
''',
    "_ramp": '''
def _ramp(owner, stops, color_mode, interpolation, hue_interpolation):
    ramp = getattr(owner, 'color_ramp', None)
    if ramp is None:
        return
    while len(ramp.elements) > 1:
        ramp.elements.remove(ramp.elements[-1])
    for i, (position, color) in enumerate(stops):
        stop = ramp.elements.new(position) if i else ramp.elements[0]
        stop.position, stop.color = position, color
    ramp.color_mode = color_mode
    ramp.interpolation = interpolation
    ramp.hue_interpolation = hue_interpolation
''',
    "_curves": '''
def _curves(owner, curves, props=(), attr='mapping'):
    mapping = getattr(owner, attr, None)
    if mapping is None:
        return
    for key, value in dict(props).items():
        setattr(mapping, key, value)
    for curve, points in zip(mapping.curves, curves):
        while len(curve.points) > 2:
            curve.points.remove(curve.points[1])
        curve.points[0].location = points[0][:2]
        curve.points[1].location = points[-1][:2]
        for x, y, _handle in points[1:-1]:
            curve.points.new(x, y)
        for p, (x, y, handle) in zip(curve.points, points):
            p.location, p.handle_type = (x, y), handle
    mapping.update()
''',
    "_profile": '''
def _profile(profile, points):
    """Custom profile of a bevel: x, y and the types of both handles."""
    while len(profile.points) > 2:
        profile.points.remove(profile.points[1])
    for x, y, _a, _b in points[1:-1]:
        profile.points.add(x, y)
    for p, (x, y, first, second) in zip(profile.points, points):
        p.location, p.handle_type_1, p.handle_type_2 = (x, y), first, second
    profile.update()
''',
    "_bind": '''
def _bind(obj, name, operator):
    """Bind a modifier to its target, with all armatures at rest."""
    rigs = [(a, a.pose_position) for a in bpy.data.armatures]
    for a, _ in rigs:
        a.pose_position = 'REST'
    state = _begin(obj)
    try:
        with bpy.context.temp_override(object=obj, active_object=obj):
            getattr(bpy.ops.object, operator)(modifier=name)
    except RuntimeError as e:
        print("Not bound:", obj.name, name, e)
    _end(obj, state)
    for a, position in rigs:
        a.pose_position = position
''',
    "_gn_inputs": '''
def _gn_inputs(modifier, values):
    """Geometry Nodes modifier inputs by position in the group interface."""
    ids = [i.identifier for i in modifier.node_group.interface.items_tree
           if i.item_type == 'SOCKET' and i.in_out == 'INPUT']
    for (index, suffix), value in values.items():
        try:
            modifier[ids[index] + suffix] = value
        except Exception as e:
            print(f'Not set: {modifier.name} input {index} = {value!r} ({e})')
''',
    "_edge_data": '''
def _edge_data(mesh, name, values):
    """Set data of single edges, given as {(vertex, vertex): value}."""
    edges = {tuple(sorted(e.vertices)): e for e in mesh.edges}
    layer = None
    if name not in ('use_edge_sharp', 'use_seam'):
        first = next(iter(values.values()))
        kind = {bool: 'BOOLEAN', int: 'INT', float: 'FLOAT'}.get(type(first), 'FLOAT_VECTOR')
        layer = mesh.attributes.new(name, kind, 'EDGE')
    for pair, value in values.items():
        edge = edges.get(pair)
        if edge and layer:
            setattr(layer.data[edge.index], 'vector' if layer.data_type == 'FLOAT_VECTOR' else 'value', value)
        elif edge:
            setattr(edge, name, value)
''',
    "_attribute": '''
def _attribute(mesh, name, kind, domain, values):
    try:
        layer = mesh.attributes.get(name) or mesh.attributes.new(name, kind, domain)
        if values:
            layer.data.foreach_set('vector' if kind in ('FLOAT2', 'FLOAT_VECTOR') else 'value', values)
    except Exception as e:
        print(f'Not created: attribute {mesh.name}.{name} ({e})')
''',
    "_begin": '''
def _begin(obj):
    """Make an object usable for operators, even if hidden or not in the scene."""
    hidden, obj.hide_viewport = obj.hide_viewport, False
    bpy.context.view_layer.update()
    added = obj.name not in bpy.context.view_layer.objects
    if added:
        bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return hidden, added
''',
    "_end": '''
def _end(obj, state):
    obj.select_set(False)
    obj.hide_viewport = state[0]
    if state[1]:
        bpy.context.scene.collection.objects.unlink(obj)
''',
    "_use_action": '''
def _use_action(owner, action, like=None):
    """Assign an action; `like` is an owner that uses the same slot."""
    data = owner.animation_data or owner.animation_data_create()
    data.action = action
    slot = _use_action.slots.get((like, action))
    if slot is not None:
        data.action_slot = next(s for s in action.slots if s.handle == slot)


_use_action.slots = {}
''',
    "_modifiers": '''
def _modifiers(curve, items):
    """Modifiers of an F-Curve: (type, properties, coefficients or points)"""
    for kind, props, extra in items:
        m = curve.modifiers.new(kind)
        for _ in range(2):  # limits are clamped against each other
            _set(m, props)
        if kind == 'GENERATOR' and extra:
            m.coefficients = extra
        elif kind == 'ENVELOPE':
            for frame, low, high in extra:
                p = m.control_points.add(frame)
                p.min, p.max = low, high
''',
    "_keys": '''
def _keys(owner, action, path, index, keys, linear_extend=False, modifiers=(), mute=False, group=None):
    """Create one F-Curve. keys: (frame, value, interpolation, easing,
    left handle, right handle, left type, right type). owner is a data-block
    or, for an action without one, (type, slot name)."""
    if hasattr(action, 'fcurve_ensure_for_datablock'):  # Blender 4.4+
        if isinstance(owner, tuple):
            slot = next((s for s in action.slots if (s.target_id_type, s.name_display) == owner), None)
            slot = slot or action.slots.new(*owner)
            layer = action.layers[0] if action.layers else action.layers.new('Layer')
            strip = layer.strips[0] if layer.strips else layer.strips.new(type='KEYFRAME')
            home = strip.channelbag(slot, ensure=True)
            curve = home.fcurves.new(path, index=index)
        else:
            curve = action.fcurve_ensure_for_datablock(owner, path, index=index)
            slot = owner.animation_data.action_slot
            _use_action.slots[owner, action] = slot.handle
            home = action.layers[0].strips[0].channelbag(slot)
    else:
        if isinstance(owner, tuple):
            action.id_root = owner[0]
        home = action
        curve = action.fcurves.find(path, index=index) or action.fcurves.new(path, index=index)
    if group:
        curve.group = home.groups.get(group) or home.groups.new(group)
    _fill_curve(curve, keys, linear_extend, modifiers)
    curve.mute = mute
''',
    "_fill_curve": '''
def _fill_curve(curve, keys, linear_extend, modifiers):
    curve.keyframe_points.add(len(keys))
    for p, (frame, value, interpolation, easing, left, right, lt, rt) in zip(
            curve.keyframe_points, keys):
        p.co = frame, value
        p.interpolation, p.easing = interpolation, easing
        p.handle_left_type, p.handle_right_type = lt, rt
        if left:
            p.handle_left, p.handle_right = left, right
    curve.extrapolation = 'LINEAR' if linear_extend else 'CONSTANT'
    _modifiers(curve, modifiers)
    curve.update()
''',
    "_nla": '''
def _nla(owner, tracks):
    """tracks: (name, properties, [(strip, action, start, properties)])"""
    data = owner.animation_data or owner.animation_data_create()
    data.action = None
    for name, props, strips in tracks:
        track = data.nla_tracks.new()
        track.name = name
        for strip_name, action, start, strip_props in strips:
            strip = track.strips.new(strip_name, int(start), action)
            slot = _use_action.slots.get((owner, action))
            if slot is not None:
                strip.action_slot = next(s for s in action.slots if s.handle == slot)
            _set(strip, strip_props)
        _set(track, props)
''',
    "_driver": '''
def _driver(owner, path, index, kind, expression, use_self, variables, curve_data=None):
    """variables: (name, type, [target properties])"""
    try:
        try:
            curve = owner.driver_add(path, index)
        except TypeError:  # not an array property
            curve = owner.driver_add(path)
    except Exception as e:
        print(f'Not created: driver {owner.name}.{path} ({e})')
        return
    driver = curve.driver
    driver.type, driver.use_self = kind, use_self
    for name, var_type, targets in variables:
        var = driver.variables.new()
        var.name, var.type = name, var_type
        for target, props in zip(var.targets, targets):
            _set(target, props)
    driver.expression = expression
    if curve_data:
        curve.keyframe_points.clear()
        for m in list(curve.modifiers):
            curve.modifiers.remove(m)
        _fill_curve(curve, *curve_data)
''',
}
# What each helper needs besides itself
SCRIPT_HELPER_NEEDS = {
    "_node": ("_new", "_set"), "_items": ("_set",), "_file_slots": ("_set",), "_interface": ("_set",), "_image": ("_set",), "_inputs": ("_sock",), "_link": ("_sock",),
    "_driver": ("_set", "_fill_curve", "_modifiers"), "_modifiers": ("_set",),
    "_keys": ("_fill_curve", "_modifiers", "_set", "_use_action"),
    "_nla": ("_set", "_use_action"), "_field": ("_begin", "_end", "_set"),
    "_text_boxes": ("_begin", "_end"), "_grid": ("_begin", "_end"),
    "_points": ("_begin", "_end"), "_bind": ("_begin", "_end"),
    "_shape_keys": ("_set",),
}

# Node groups get new socket identifiers, so their sockets go by position.
# Sockets that Blender 5.0 renamed: node -> (inputs, outputs)
_FIRST_COLORS = {"Image": "Color1", "Image_001": "Color2"}
SOCKETS_RENAMED = {
    "CompositorNodeAlphaOver": (
        {"Image": "Background", "Image_001": "Foreground"}, {}),
    "CompositorNodeBokehBlur": ({"Bounding box": "Mask"}, {}),
    "CompositorNodeColorCorrection": (
        {f"{k} Lift": f"{k} Offset" for k in (
            "Master", "Highlights", "Midtones", "Shadows")}, {}),
    "CompositorNodeDisplace": ({"Vector": "Displacement"}, {}),
    "CompositorNodeLevels": ({}, {"Std Dev": "Standard Deviation"}),
    "CompositorNodeRGB": ({}, {"RGBA": "Color"}),
    "CompositorNodeRotate": ({"Degr": "Angle"}, {}),
    "CompositorNodeZcombine": (
        {"Image": "A", "Z": "Depth A", "Image_001": "B", "Z_001": "Depth B"},
        {"Image": "Result", "Z": "Depth"}),
    "CompositorNodeGamma": ({"Image": "Color"}, {"Image": "Color"}),
    "CompositorNodeMixRGB": (_FIRST_COLORS, {"Image": "Color"}),
    "CompositorNodeValToRGB": ({}, {"Image": "Color"}),
}
for _names in ("R G B", "H S V", "Y Cb Cr", "Y U V"):
    _kind = "".join(n[0] for n in _names.split())
    _parts = dict(zip(_names.split(), ("Red", "Green", "Blue")))
    SOCKETS_RENAMED[f"CompositorNodeSep{_kind}A"] = ({}, _parts)
    SOCKETS_RENAMED[f"CompositorNodeComb{_kind}A"] = (_parts, {})
    if _kind in ("RGB", "HSV"):
        SOCKETS_RENAMED[f"ShaderNodeSeparate{_kind}"] = (
            {"Image": "Color"}, _parts)
        SOCKETS_RENAMED[f"ShaderNodeCombine{_kind}"] = (
            _parts, {"Image": "Color"})
SOCKETS_BY_POSITION = {"ShaderNodeGroup", "GeometryNodeGroup",
                       "CompositorNodeGroup",
                       "NodeGroupInput", "NodeGroupOutput"}
# Nodes whose sockets come from item lists:
# (RNA name, stored list, stored length, arguments of "new", further fields)
DOMAINS = {0: "POINT", 1: "EDGE", 2: "FACE", 3: "CORNER", 4: "CURVE",
           5: "INSTANCE", 6: "LAYER"}
STRUCTURE_TYPES = {0: "AUTO", 1: "SINGLE", 2: "DYNAMIC", 3: "FIELD", 4: "GRID"}
SOCKET_TYPES = {0: "FLOAT", 1: "VECTOR", 2: "RGBA", 3: "SHADER", 4: "BOOLEAN",
                6: "INT", 7: "STRING", 8: "OBJECT", 9: "IMAGE",
                10: "GEOMETRY", 11: "COLLECTION", 12: "TEXTURE",
                13: "MATERIAL", 14: "ROTATION", 15: "MENU", 16: "MATRIX",
                17: "BUNDLE", 18: "CLOSURE"}
# Capture Attribute stores the type of the attribute instead of the socket
ATTRIBUTE_SOCKETS = {10: "FLOAT", 11: "INT", 17: "RGBA", 20: "MATRIX",
                     47: "RGBA", 48: "VECTOR", 50: "BOOLEAN", 52: "ROTATION"}
_ITEM_STRUCTURE = (("structure_type", "structure_type", STRUCTURE_TYPES),)
NODE_ITEMS = {
    "GeometryNodeRepeatOutput": (
        ("repeat_items", "items", "items_num", "socket_type", ()),),
    "GeometryNodeSimulationOutput": (
        ("state_items", "items", "items_num", "socket_type",
         (("attribute_domain", "attribute_domain", DOMAINS),)),),
    "GeometryNodeForeachGeometryElementOutput": (
        ("input_items", "input_items.items", "input_items.items_num",
         "socket_type", ()),
        ("main_items", "main_items.items", "main_items.items_num",
         "socket_type", ()),
        ("generation_items", "generation_items.items",
         "generation_items.items_num", "socket_type",
         (("domain", "domain", DOMAINS),))),
    "GeometryNodeBake": (
        ("bake_items", "items", "items_num", "socket_type",
         (("attribute_domain", "attribute_domain", DOMAINS),
          ("is_attribute", "flag", 1))),),
    "GeometryNodeCaptureAttribute": (
        ("capture_items", "capture_items", "capture_items_num",
         "data_type", ()),),
    "GeometryNodeMenuSwitch": (
        ("enum_items|enum_definition.enum_items",
         "enum_definition.items_array", "enum_definition.items_num", "name",
         (("description", "description", None),)),),
    "GeometryNodeIndexSwitch": (
        ("index_switch_items", "items", "items_num", "", ()),),
    "GeometryNodeViewer": (
        ("viewer_items", "items", "items_num", "socket_type", ()),),
    "GeometryNodeFieldToGrid": (
        ("grid_items", "items", "items_num", "data_type", ()),),
    "FunctionNodeFormatString": (
        ("format_items", "items", "items_num", "socket_type", ()),),
    "CompositorNodeOutputFile": (
        ("file_output_items", "items", "items_count", "socket_type",
         (("save_as_render", "save_as_render", "bool"),
          ("override_node_format", "override_node_format", "bool"))),),
    "NodeCombineBundle": (
        ("bundle_items", "items", "items_num", "socket_type",
         _ITEM_STRUCTURE),),
    "NodeSeparateBundle": (
        ("bundle_items", "items", "items_num", "socket_type",
         _ITEM_STRUCTURE),),
    "NodeClosureOutput": (
        ("input_items", "input_items.items", "input_items.items_num",
         "socket_type", _ITEM_STRUCTURE),
        ("output_items", "output_items.items", "output_items.items_num",
         "socket_type", _ITEM_STRUCTURE)),
    "NodeEvaluateClosure": (
        ("input_items", "input_items.items", "input_items.items_num",
         "socket_type", _ITEM_STRUCTURE),
        ("output_items", "output_items.items", "output_items.items_num",
         "socket_type", _ITEM_STRUCTURE)),
}
# Settings of node group sockets
INTERFACE_FLAGS = (("hide_value", 4), ("hide_in_modifier", 8),
                   ("force_non_field", 32), ("layer_selection_field", 64),
                   ("is_inspect_output", 128), ("is_panel_toggle", 256),
                   ("menu_expanded", 512), ("optional_label", 1024))
INTERFACE_DEFAULTS = {1: "INDEX", 2: "ID_OR_INDEX", 3: "NORMAL",
                      4: "POSITION", 5: "INSTANCE_TRANSFORM",
                      6: "HANDLE_LEFT", 7: "HANDLE_RIGHT"}
SOCKET_SUBTYPES = {1: "FILE_PATH", 14: "PERCENTAGE", 15: "FACTOR",
                   327696: "ANGLE", 393233: "TIME", 458769: "TIME_ABSOLUTE",
                   65554: "DISTANCE", 852012: "WAVELENGTH",
                   917549: "COLOR_TEMPERATURE", 983086: "FREQUENCY",
                   65557: "TRANSLATION", 22: "DIRECTION", 524311: "VELOCITY",
                   589848: "ACCELERATION", 327706: "EULER", 29: "XYZ"}
# Curves in settings: (RNA name, DNA path, (setting, values with the curve))
CURVE_MAPS = {
    "MOD/HOOK": (("falloff_curve", "curfalloff",
                  ("falloff_type", ("CURVE",))),),
    "MOD/WARP": (("falloff_curve", "curfalloff",
                  ("falloff_type", ("CURVE",))),),
    "MOD/VERTEX_WEIGHT_EDIT": (("map_curve", "cmap_curve",
                                ("falloff_type", ("CURVE",))),),
    "MOD/VERTEX_WEIGHT_PROXIMITY": (("map_curve", "cmap_curve",
                                     ("falloff_type", ("CURVE",))),),
    "PARTICLES": (
        ("clump_curve", "clumpcurve", ("use_clump_curve", (True,))),
        ("roughness_curve", "roughcurve", ("use_roughness_curve", (True,))),
        ("twist_curve", "twistcurve", ("use_twist_curve", (True,)))),
    "SCENE": (("view_settings.curve_mapping", "view_settings.curve_mapping",
               ("view_settings.use_curve_mapping", (True,))),),
}
CURVE_MAPS.update({
    "MOD/GREASE_PENCIL_" + kind: ((
        "custom_curve", "influence.custom_curve",
        ("use_custom_curve", (True,))),)
    for kind in ("COLOR", "HOOK", "NOISE", "OPACITY", "SMOOTH", "THICKNESS",
                 "TINT")})
# Modifiers that store how the mesh is attached to a target: DNA fields that
# show it and the operator that does it again
BINDINGS = {
    "SURFACE_DEFORM": ("verts", "surfacedeform_bind"),
    "MESH_DEFORM": ("bindcagecos", "meshdeform_bind"),
    "LAPLACIANDEFORM": ("vertexco", "laplaciandeform_bind"),
    "CORRECTIVE_SMOOTH": ("bind_coords", "correctivesmooth_bind"),
}
# Modifiers with parts that are not converted
INCOMPLETE_MODIFIERS = {
    "DYNAMIC_PAINT": "the settings of canvas and brush",
    "GREASE_PENCIL_DASH": "the list of segments",
    "GREASE_PENCIL_TIME": "the list of segments",
    "GREASE_PENCIL_TINT": "the color ramp",
}
# DNA struct -> bpy.data collection, for references between data-blocks
DATA_COLLECTIONS = {
    "Object": "objects", "Collection": "collections", "Image": "images",
    "Material": "materials", "NodeTree": "node_groups",
    "bNodeTree": "node_groups", "Text": "texts", "bAction": "actions",
    "Mesh": "meshes", "Curve": "curves", "Lamp": "lights",
    "Camera": "cameras", "bArmature": "armatures", "World": "worlds",
    "Scene": "scenes", "Lattice": "lattices", "Speaker": "speakers",
    "MetaBall": "metaballs", "Tex": "textures",
    "ParticleSettings": "particles", "VFont": "fonts", "bSound": "sounds",
}
# Properties that decide which values others accept are set first.
SET_FIRST = {k: i for i, k in enumerate((
    "dimensions", "data_type", "fluid_type", "render.use_preview_range", "display_settings.display_device",
    "view_settings.view_transform", "render.image_settings.media_type",
    "render.image_settings.file_format", "format.media_type",
    "format.file_format"))}

# Value and RGB nodes keep their setting in the output socket.
VALUE_IN_OUTPUT_NODES = {
    "ShaderNodeValue", "ShaderNodeRGB", "ShaderNodeNormal",
    "CompositorNodeValue", "CompositorNodeRGB", "CompositorNodeNormal"}
KNOWN_NODE_TYPES |= {"NodeFrame", "NodeReroute", "NodeGroupInput",
                     "NodeGroupOutput", "ShaderNodeGroup", "GeometryNodeGroup",
                     "CompositorNodeGroup"}


def modifier_bpy_type(class_name):
    known = DNA_CLASS_TYPES.get(class_name, "")
    if known.startswith("MOD/"):
        return known[4:]
    if class_name in MODIFIER_EXCEPTIONS:
        return MODIFIER_EXCEPTIONS[class_name]
    stem = class_name
    for suf in ("ModifierData", "Modifier"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    return camel_to_bpy(stem)


# ----------------------------------------------------------------------
# Access to raw blocks (** pointer arrays, text lines, attributes ...)
# ----------------------------------------------------------------------

class Reader:
    def __init__(self, bf):
        self.bf = bf
        self.overrides = {}  # ptr -> (blk, bytes) for expanded single attributes
        self.endian = bf.header.endian.value  # '<' or '>'
        self.ptr_size = 8 if bf.header.arch.value == "Q" else 4
        self.ptr_fmt = self.endian + ("Q" if self.ptr_size == 8 else "I")
        self.addr_map = {}
        for blk, off in bf.blocks:
            self.addr_map[blk.addr] = (blk, off)
        # All blocks per address in file order (for v1 files, where address IDs
        # are assigned anew per ID and can therefore occur several times)
        self.addr_multi = {}
        for blk, off in bf.blocks:
            self.addr_multi.setdefault(blk.addr, []).append((blk, off))

    def block_bytes(self, ptr):
        ov = self.overrides.get(ptr)
        if ov is not None:
            return ov
        ent = self.addr_map.get(ptr)
        if not ent:
            return None, None
        blk, off = ent
        try:
            return blk, self.bf._read_block(blk, off)
        except Exception:
            return blk, None

    def block_bytes_after(self, ptr, anchor):
        """Read the block at an address. If the address is ambiguous (v1 files
        assign address IDs anew per ID), take the first block AFTER the
        anchor (file offset), because the data of an ID directly follow its
        ID block in the file. Returns (blk, bytes, offset)."""
        cands = self.addr_multi.get(ptr)
        if not cands:
            return None, None, None
        chosen = cands[0]
        if len(cands) > 1 and anchor is not None:
            for ent in cands:
                if ent[1] > anchor:
                    chosen = ent
                    break
        blk, off = chosen
        try:
            return blk, self.bf._read_block(blk, off), off
        except Exception:
            return blk, None, off

    def sdna_type_name(self, blk):
        try:
            s = self.bf.index.structures[blk.sdna]
            return self.bf.index.type_names[s.index]
        except Exception:
            return "?"

    def decode_ptr_array(self, ptr, count):
        if not ptr or count <= 0:
            return []
        blk, data = self.block_bytes(ptr)
        if data is None:
            return []
        out = []
        for i in range(count):
            o = i * self.ptr_size
            if o + self.ptr_size > len(data):
                break
            out.append(struct.unpack_from(self.ptr_fmt, data, o)[0])
        return out

    def obj_from_addr(self, ptr):
        if not ptr:
            return None
        try:
            r = self.bf._from_address(ptr)
            return r
        except Exception:
            return None

    def name_from_ptr(self, ptr):
        o = self.obj_from_addr(ptr)
        return obj_name(o) if o is not None else None


# ----------------------------------------------------------------------
# Generic extraction
# ----------------------------------------------------------------------

def walk_linked(first, max_items=1000000):
    """Follow a linked list through .next (protected against endless loops)."""
    out = []
    seen = set()
    cur = first
    while cur is not None and len(out) < max_items:
        if id(cur) in seen:
            break
        seen.add(id(cur))
        out.append(cur)
        nxt = safe_get(cur, "next")
        if nxt is cur:
            break
        cur = nxt
    return out


def as_list(v):
    """tinyblend returns a single object instead of a tuple for count == 1."""
    if v is None:
        return []
    if isinstance(v, (tuple, list)):
        return list(v)
    return [v]


def listbase_items(lb, max_items=1000000):
    if lb is None:
        return []
    return walk_linked(safe_get(lb, "first"), max_items)


def simple_scalar(v):
    """Turn a tinyblend field value into a simple Python value or None."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return v
    if isinstance(v, bytes):
        if len(v) == 1:
            return v[0]
        s = cstr(v)
        # keep it only if it looks like text
        if s and all(32 <= ord(ch) < 127 or ord(ch) > 127 for ch in s):
            # short, plausible strings; drop long padding arrays
            if len(s) <= 80:
                return s
        return None
    if isinstance(v, tuple):
        vals = []
        for x in v:
            sx = simple_scalar(x)
            if sx is None:
                return None
            vals.append(sx)
        return tuple(vals)
    return None


def simple_props(obj, skip=()):
    """All simple (scalar) fields of an SDNA object as dict."""
    out = {}
    if obj is None:
        return out
    skip = set(skip)
    for a in dir(obj):
        if a.startswith("_") or a.startswith("ptr_"):
            continue
        if a in ("file", "tree", "CACHE", "CLASSES", "FMT", "VERSION"):
            continue
        if a in skip or a.startswith("f_pad") or a.startswith("_pad") or a == "pad":
            continue
        try:
            v = getattr(obj, a)
        except Exception:
            continue
        sv = simple_scalar(v)
        if sv is None:
            continue
        # leave out empty strings and tuples of zeros
        if sv == "" :
            continue
        out[a] = sv
    return out


# ----------------------------------------------------------------------
# Exporter
# ----------------------------------------------------------------------

class _AttrLayer:
    """Pseudo CustomDataLayer for the attribute storage (Blender >= 5.0).

    Offers the attributes the exporter expects: ``name`` (bytes), ``type``
    (old CD type code) and ``ptr_data`` (address of the element data, as in
    a real CustomDataLayer)."""

    __slots__ = ("name", "type", "ptr_data", "domain", "data_type")

    def __init__(self, name_b, ltype, data_ptr, domain, data_type):
        self.name = name_b
        self.type = ltype
        self.ptr_data = data_ptr
        self.domain = domain
        self.data_type = data_type


def _attr_legacy_type(name, domain, dtype):
    """Map a type code of the attribute storage to the old CustomData type
    code the exporter looks for."""
    if name == "position":
        return 48                      # CD_PROP_FLOAT3
    if "deform" in name:
        return 2                       # CD_MDEFORMVERT
    if name == "material_index":
        return 11                      # CD_PROP_INT32
    if domain == 3 and dtype == 3:
        return 11                      # .corner_vert / .corner_edge
    if domain == 3 and dtype == 6:
        return 49                      # CD_PROP_FLOAT2 (UV)
    if dtype == 0:
        return 50                      # bool (sharp_face, .select_*)
    if dtype == 9:
        return 17                      # BYTE_COLOR
    if dtype in (7, 8, 10):
        return 47                      # FLOAT_COLOR (the stride is checked)
    return 0



def _m4_identity():
    return ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))


def _m4_mul(A, B):
    return tuple(tuple(sum(A[i][k] * B[k][j] for k in range(4)) for j in range(4)) for i in range(4))


def _m4_apply(M, v):
    x, y, z = v
    return (M[0][0] * x + M[0][1] * y + M[0][2] * z + M[0][3],
            M[1][0] * x + M[1][1] * y + M[1][2] * z + M[1][3],
            M[2][0] * x + M[2][1] * y + M[2][2] * z + M[2][3])


def _v3(seq, dflt):
    try:
        s = [float(x) for x in (seq or ())]
    except Exception:
        s = []
    if len(s) < 3:
        s = s + [float(x) for x in dflt]
    return s[:3]


def _rot_axis_mat(ax, ang):
    c = math.cos(ang); s = math.sin(ang)
    if ax == 0:
        return ((1, 0, 0, 0), (0, c, -s, 0), (0, s, c, 0), (0, 0, 0, 1))
    if ax == 1:
        return ((c, 0, s, 0), (0, 1, 0, 0), (-s, 0, c, 0), (0, 0, 0, 1))
    return ((c, -s, 0, 0), (s, c, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))


def _quat_mat(q):
    w = float(q[0]); x = float(q[1]); y = float(q[2]); z = float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z) or 1.0
    w, x, y, z = w / n, x / n, y / n, z / n
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0.0),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0.0),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0.0),
        (0.0, 0.0, 0.0, 1.0))


def _axisangle_mat(axis, angle):
    ax, ay, az = _v3(axis, (0, 0, 1))
    n = math.sqrt(ax * ax + ay * ay + az * az) or 1.0
    ax, ay, az = ax / n, ay / n, az / n
    a = float(angle or 0.0); c = math.cos(a); s = math.sin(a); t = 1 - c
    return (
        (t * ax * ax + c, t * ax * ay - s * az, t * ax * az + s * ay, 0.0),
        (t * ax * ay + s * az, t * ay * ay + c, t * ay * az - s * ax, 0.0),
        (t * ax * az - s * ay, t * ay * az + s * ax, t * az * az + c, 0.0),
        (0.0, 0.0, 0.0, 1.0))


def _eval_fcurve_keys(keys, frame):
    """Evaluate sorted fcurve keyframes at ``frame`` (constant hold at the
    ends, linear/constant/bezier interpolation per keyframe)."""
    if not keys:
        return None
    if frame <= keys[0]["frame"]:
        return keys[0]["value"]
    if frame >= keys[-1]["frame"]:
        return keys[-1]["value"]
    lo, hi = 0, len(keys) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if keys[mid]["frame"] <= frame:
            lo = mid
        else:
            hi = mid
    k0, k1 = keys[lo], keys[hi]
    f0, v0 = float(k0["frame"]), float(k0["value"])
    f1, v1 = float(k1["frame"]), float(k1["value"])
    if f1 <= f0:
        return v0
    ipo = int_val(k0.get("ipo"), 1)
    if ipo == 0:
        return v0
    if ipo == 1:
        return v0 + (v1 - v0) * (frame - f0) / (f1 - f0)
    hr = k0.get("hr")
    hl = k1.get("hl")
    p1x, p1y = (float(hr[0]), float(hr[1])) if hr else (f0, v0)
    p2x, p2y = (float(hl[0]), float(hl[1])) if hl else (f1, v1)
    p1x = min(max(p1x, f0), f1)
    p2x = min(max(p2x, f0), f1)
    # x(t) is monotonic (after clamping) -> bisection
    t_lo, t_hi = 0.0, 1.0
    for _ in range(24):
        t = 0.5 * (t_lo + t_hi)
        mt = 1.0 - t
        x = (mt * mt * mt * f0 + 3 * mt * mt * t * p1x
             + 3 * mt * t * t * p2x + t * t * t * f1)
        if x < frame:
            t_lo = t
        else:
            t_hi = t
    t = 0.5 * (t_lo + t_hi)
    mt = 1.0 - t
    return (mt * mt * mt * v0 + 3 * mt * mt * t * p1y
            + 3 * mt * t * t * p2y + t * t * t * v1)


_MP_EXP = None


def _mp_resolve_jobs(options):
    """Number of workers for the parallel extraction.

    Default: all CPU cores. Turned off with BLEND2CODE_JOBS=0/off, or set
    with options["jobs"] / --jobs (CLI)."""
    _raw = None
    if options:
        _raw = options.get("jobs")
    if _raw in (None, "", 0):
        _raw = os.environ.get("BLEND2CODE_JOBS") or None
    if _raw is not None:
        if isinstance(_raw, str) and _raw.strip().lower() in ("off", "serial", "none", "no"):
            return 0
        try:
            _j = int(_raw)
        except Exception:
            return 0
        if _j <= 0:
            return 0
        return max(1, min(_j, os.cpu_count() or 1))
    return os.cpu_count() or 1


def _mp_min_bytes():
    """Minimum file size for parallel extraction (below that, starting the
    processes takes longer than it saves)."""
    try:
        return max(0, int(os.environ.get("BLEND2CODE_MP_MIN_BYTES", "4000000")))
    except Exception:
        return 4000000


def _mp_worker_init(path, filename, options, mesh_caps):
    global _MP_EXP
    with open(path, "rb") as _fh:
        _data = _fh.read()
    _exp = BlendExporter(_data, filename=filename,
                         options=dict(options or {}))
    if mesh_caps is not None:
        _exp._mesh_caps = dict(mesh_caps)
    _exp.open()
    _MP_EXP = _exp


def _mp_extract_object(task):
    _idx, _addr = task
    _exp = _MP_EXP
    _snap = {
        "meshes": set(_exp.meshes), "curves": set(_exp.curves),
        "gp_data": set(_exp.gp_data), "armatures": set(_exp.armatures),
        "actions": set(_exp.actions), "simple_data": set(_exp.simple_data),
        "n_obj": len(_exp.objects_info), "n_warn": len(_exp.warnings),
    }
    _err = None
    try:
        _obj = _exp.bf._from_address(_addr)
        _exp.extract_object(_obj)
    except Exception as _e:
        _err = str(_e)
    _pl = {"index": _idx, "error": _err, "info": None,
           "meshes": {}, "curves": {}, "gp_data": {}, "armatures": {},
           "actions": {}, "simple_data": {},
           "warnings": list(_exp.warnings[_snap["n_warn"]:]),
           "truncated": bool(getattr(_exp, "_truncated", False)),
           "reduced": bool(getattr(_exp, "_reduced", False))}
    if len(_exp.objects_info) > _snap["n_obj"]:
        _pl["info"] = _exp.objects_info[-1]
    for _attr in ("meshes", "curves", "gp_data", "armatures", "actions",
                  "simple_data"):
        _old = _snap[_attr]
        for _k, _v in getattr(_exp, _attr).items():
            if _k not in _old:
                _pl[_attr][_k] = _v
    return _pl


# Used when a file contains no readable scene
DEFAULT_SCENE = {
    "name": "", "engine": "", "fps": 24, "fps_base": 1.0, "frame_start": 1,
    "frame_end": 250, "frame_current": 1, "res_x": 1920, "res_y": 1080,
    "camera": None, "world": None, "fields": [], "current": True}


def _vertex_shares(sizes, cap):
    """Vertex budget per mesh. Every mesh may keep a minimum, so that small
    ones stay as they are; the rest is shared in proportion to the size.
    sizes: [(name, vertices)]"""
    sizes = [(name, n) for name, n in sizes if n > 0]
    total = sum(n for _name, n in sizes)
    if total <= cap:
        return dict(sizes)
    minimum = max(1, min(100, cap // len(sizes) // 2))
    shares = {name: min(n, minimum) for name, n in sizes}
    room = max(0, cap - sum(shares.values()))
    over = sum(n - shares[name] for name, n in sizes) or 1
    return {name: shares[name] + room * (n - shares[name]) // over
            for name, n in sizes}


class BlendExporter:
    def __init__(self, data, filename="scene.blend", options=None):
        self.options = {
            "embed_geometry": True,
            "include_texts": True,
            "include_animation": True,
            "include_nodes": True,
            "max_verts": 100000000,
            "rekonstruktiv": False,
            "kompakt": False,
            "comments": True,
            "include_uvs": True,
            "embed_images": True,
        }
        if options:
            self.options.update(options)
        self.raw = data
        self.filename = filename
        self.warnings = []
        self.bf = None
        self.reader = None
        self._progress_cb = None
        self.version_str, self.version = "unknown", 0
        self.objects_info = []
        self.meshes = {}       # name -> info
        self.curves = {}
        self.gp_data = {}
        self.node_groups = {}
        self.armatures = {}
        self.materials = {}
        self.texts = {}
        self.images = {}
        self.actions = {}
        self.lamps = {}
        self.cameras = {}
        self.collections = {}
        self.fonts, self.sounds = {}, {}  # name -> path, packed content
        self.textures, self.particles = {}, {}
        self.simple_data = {}  # lattice/meta/pointcloud/volume/speaker/gpencil...
        self.scenes_info = []
        self.worlds = {}
        self.total_verts = 0
        self.total_polys = 0
        self._verts_budget_used = 0
        self._mesh_caps = None
        self._full_meshes = None
        self.mesh_code_size = 0
        self._truncated = False
        self._reduced = False
        self._auto_target = None
        self._old_vgroups = None  # mesh name -> group names (before 3.0)

    # -- Warnings -------------------------------------------------------------
    def _progress(self, percent, text):
        if self._progress_cb is not None:
            self._progress_cb(percent, text)

    def warn(self, msg):
        if msg not in self.warnings:
            self.warnings.append(msg)

    # -- Open -----------------------------------------------------------------
    def open(self):
        data = decompress_blend(self.raw)
        try:
            self.bf = BlenderFile(data)
        except Exception as e:
            raise BlendExportError(
                f"The file could not be parsed: {e} "
                f"(format after decompression: {_magic_hint(data)}; "
                f"first bytes: {data[:16]!r}). It is damaged, incomplete or "
                "was saved by a newer Blender version. Open it in Blender "
                "and save it again.") from e
        v = self.bf.header.version
        self.version_str = f"{v.major}.{v.minor}.{v.rev}"
        self.version = v.major * 100 + v.minor
        self.reader = Reader(self.bf)

    def close(self):
        try:
            if self.bf is not None:
                self.bf.close()
        except Exception:
            pass
        self.bf = None
        gc.collect()

    def list_struct(self, struct_name):
        try:
            return list(self.bf.list(struct_name))
        except Exception:
            return []

    # -- ID properties --------------------------------------------------------
    def extract_idprops(self, idfield):
        """Custom properties of a data-block. The settings of Cycles are
        stored in the same way and come back as "cycles..." dicts."""
        result = self._idprop_group(idfield)
        # Blender >= 5.0 keeps settings of add-ons apart
        system = safe_get(idfield, "system_properties")
        if system is not None:
            result.update(
                (k, v) for k, v in self._idprop_group(
                    type("_Props", (), {"properties": system})).items()
                if k.startswith("cycles"))
        return result

    def _idprop_group(self, idfield):
        result = {}
        root = safe_get(idfield, "properties")
        if root is None:
            return result

        def decode_array(prop):
            data_obj = safe_get(prop, "data")
            ptr = ptr_of(data_obj, "pointer") if data_obj is not None else 0
            subtype = int_val(safe_get(prop, "subtype"))
            length = int_val(safe_get(prop, "len"))
            totallen = int_val(safe_get(prop, "totallen"))
            blk, raw = self.reader.block_bytes(ptr) if ptr else (None, None)
            if raw is None:
                resolved = safe_get(data_obj, "pointer")
                return simple_scalar(resolved)
            fmtmap = {1: ("i", 4), 2: ("f", 4), 8: ("d", 8), 11: ("d", 8)}
            if subtype in fmtmap:
                fc, sz = fmtmap[subtype]
                n = length if length > 0 else (totallen // sz if totallen else 0)
                if n > 0 and raw is not None:
                    n = min(n, len(raw) // sz)
                try:
                    return list(struct.unpack(
                        self.reader.endian + fc * n, raw[: n * sz]))
                except Exception:
                    return None
            # read VECTOR / COLOR as float array
            n = length if 0 < length <= 16 else (totallen // 4 if totallen else 0)
            if n:
                try:
                    return list(struct.unpack(
                        self.reader.endian + "f" * n, raw[: 4 * n]))
                except Exception:
                    return None
            return None

        def walk(prop, out):
            guard = 0
            while prop is not None and guard < 10000:
                guard += 1
                name = cstr(safe_get(prop, "name"))
                typ = int_val(safe_get(prop, "type"), -1)
                data_obj = safe_get(prop, "data")
                val = None
                is_group = typ == 6
                if is_group:
                    children = {}
                    sub = None
                    if data_obj is not None:
                        grp = safe_get(data_obj, "group")
                        sub = safe_get(grp, "first") if grp is not None else None
                    walk(sub, children)
                    if name != "RNA_struct_idprops":
                        out[name] = children
                    else:
                        out.update(children)
                elif typ == 0:  # STRING
                    val = None
                    _sp = ptr_of(data_obj, "pointer") if data_obj is not None else 0
                    if _sp:
                        _sb, _sraw = self.reader.block_bytes(_sp)
                        if _sraw is not None:
                            val = cstr(bytes(_sraw))
                    if val is None:
                        p = safe_get(data_obj, "pointer") if data_obj else None
                        val = cstr(p) if isinstance(p, (bytes, bytearray)) else simple_scalar(p)
                    out[name] = val
                elif typ == 1:  # INT
                    out[name] = int_val(safe_get(data_obj, "val"))
                elif typ == 2:  # FLOAT (bits in the int field)
                    raw_i = int_val(safe_get(data_obj, "val"))
                    try:
                        out[name] = struct.unpack(
                            self.reader.endian + "f",
                            struct.pack(self.reader.endian + "i", raw_i))[0]
                    except Exception:
                        out[name] = raw_i
                elif typ in (3, 5):  # ARRAY (5 = current, 3 = old files)
                    out[name] = decode_array(prop)
                elif typ == 10:  # BOOL
                    out[name] = bool(int_val(safe_get(data_obj, "val")))
                elif typ == 7:  # ID
                    out[name] = data_ref(safe_get(data_obj, "pointer"))
                elif typ == 9:  # group array
                    out[name] = None
                elif typ in (8, 11):  # DOUBLE (val + val2 as 64 bits)
                    try:
                        lo = int_val(safe_get(data_obj, "val"))
                        hi = int_val(safe_get(data_obj, "val2"))
                        out[name] = struct.unpack(
                            self.reader.endian + "d",
                            struct.pack(self.reader.endian + "ii", lo, hi))[0]
                    except Exception:
                        out[name] = None
                else:
                    p = safe_get(data_obj, "pointer") if data_obj else None
                    sv = simple_scalar(p)
                    out[name] = sv if sv is not None else (
                        int_val(safe_get(data_obj, "val")) if data_obj else None)
                prop = safe_get(prop, "next")

        # the root is a group whose name depends on the version of Blender
        group = safe_get(safe_get(root, "data"), "group")
        walk(safe_get(group, "first") if int_val(
            safe_get(root, "type"), -1) == 6 else root, result)
        if len(result) == 1 and isinstance(
                result.get("RNA_struct_idprops"), dict):
            return result["RNA_struct_idprops"]
        return result

    # -- Mesh geometry --------------------------------------------------------
    def _layer_data_ptr(self, lay):
        return ptr_of(lay, "data")

    def _decode_float_layer(self, ptr, count):
        blk, raw = self.reader.block_bytes(ptr)
        if raw is None or count <= 0:
            return None
        need = count * 3
        if len(raw) < need * 4:
            return None
        vals = struct.unpack(self.reader.endian + "f" * need, raw[: need * 4])
        return [tuple(vals[i:i + 3]) for i in range(0, len(vals), 3)]

    def _decode_int_layer(self, ptr, count, stride=None):
        blk, raw = self.reader.block_bytes(ptr)
        if raw is None or count <= 0:
            return None
        if stride is None:
            stride = max(1, len(raw) // count) if count else 4
        if stride == 4 and array("i").itemsize == 4:
            vals = array("i", bytes(raw[: min(count, len(raw) // 4) * 4]))
            if (self.reader.endian == ">") != (sys.byteorder == "big"):
                vals.byteswap()
            return vals.tolist()
        out = []
        for i in range(count):
            o = i * stride
            if o + 4 > len(raw):
                break
            out.append(struct.unpack_from(self.reader.endian + "i", raw, o)[0])
        return out

    def _decode_vec2_layer(self, ptr, count):
        blk, raw = self.reader.block_bytes(ptr)
        if raw is None or count <= 0:
            return None
        need = count * 2
        if len(raw) < need * 4:
            return None
        vals = array("f", bytes(raw[: need * 4]))
        if (self.reader.endian == ">") != (sys.byteorder == "big"):
            vals.byteswap()
        return _Pairs(vals)

    def _cd_layers(self, mesh, domain):
        cd = safe_get(mesh, domain)
        layers = safe_get(cd, "layers") if cd is not None else None
        out = []
        if isinstance(layers, tuple):
            out = list(layers)
        elif layers is not None and safe_get(layers, "name") is not None \
                and safe_get(layers, "type") is not None \
                and safe_get(layers, "ptr_data", None) is not None:
            # A single layer (totlayer == 1) comes back as one object
            out = [layers]
        elif layers is not None:
            out = listbase_items(layers)
        # Blender >= 5.0: geometry attributes are in the attribute storage,
        # others (e.g. vertex groups) still in CustomData -> join both.
        try:
            extra = self._attr_layers(mesh, domain)
        except Exception:
            extra = []
        if extra:
            seen = {cstr(safe_get(l, "name")) for l in out}
            for lay in extra:
                nm = cstr(safe_get(lay, "name"))
                if nm not in seen:
                    out.append(lay)
                    seen.add(nm)
        # v1 files: find the layer data with the anchor (block offset of the
        # mesh) and register it as override, so that the decoders, which only
        # see the address, get the right block of an ID.
        if out and getattr(self.bf, 'blend_format_version', 0) >= 1:
            anchor = getattr(mesh, '_blk_off', None)
            if anchor is not None:
                for lay in out:
                    p = self._layer_data_ptr(lay)
                    if p:
                        _b, _raw, _o = self.reader.block_bytes_after(p, anchor)
                        if _raw is not None:
                            self.reader.overrides[p] = (_b, _raw)
        return out

    def _sdna_field_offsets(self, type_name):
        """Field offsets of an SDNA struct by the C layout rules.

        Returns (offsets {field name: offset}, struct size) or (None, 0).
        Only for flat structs with scalar and pointer fields (Attribute,
        AttributeArray, AttributeSingle)."""
        if not hasattr(self, '_sdna_off_cache'):
            self._sdna_off_cache = {}
        if type_name in self._sdna_off_cache:
            return self._sdna_off_cache[type_name]
        result = (None, 0)
        try:
            bf = self.bf
            tn = bf.index.type_names
            ti = tn.index(type_name)
            struct = None
            for s in bf.index.structures:
                si = s[0] if isinstance(s, (tuple, list)) else s.index
                if si == ti:
                    struct = s
                    break
            fields = struct[1] if isinstance(struct, (tuple, list)) else struct.fields
            ps = self.reader.ptr_size
            offs = {}
            off = 0
            maxalign = 1
            for f in fields:
                fname = bf.index.field_names[f[1]]
                count = 1
                if '[' in fname:
                    fname, cnt = fname.split('[', 1)
                    count = int(cnt.rstrip(']'))
                is_ptr = fname.startswith('*')
                while fname.startswith('*'):
                    fname = fname[1:]
                if is_ptr:
                    esize = ealign = ps
                    totsize = ps
                else:
                    esize = bf.index.type_sizes[f[0]]
                    ealign = min(esize, ps) if esize else 1
                    totsize = esize * count
                if ealign > maxalign:
                    maxalign = ealign
                if ealign > 1:
                    off = -(-off // ealign) * ealign
                offs[fname] = off
                off += totsize
            result = (offs, -(-off // maxalign) * maxalign if maxalign > 1 else off)
        except Exception:
            result = (None, 0)
        self._sdna_off_cache[type_name] = result
        return result

    def _attribute_entries(self, obj, ast):
        """Read the entries of an AttributeStorage as raw data.

        Returns (entries, array_offset); entries are tuples
        (name_bytes, data_type, domain, storage_type, data_ptr).
        The array is found with the file anchor (block offset of the object),
        because address IDs occur several times in v1 files. The tuple of the
        parser is used only if that fails."""
        ptr_arr = ptr_of(ast, "dna_attributes")
        anchor = getattr(obj, "_blk_off", None)
        if ptr_arr:
            blk, raw, arr_off = self.reader.block_bytes_after(ptr_arr, anchor)
            if raw:
                offs, ssize = self._sdna_field_offsets("Attribute")
                if offs and ssize and 'name' in offs and 'data' in offs:
                    ps = self.reader.ptr_size
                    en = self.reader.endian
                    pf = 'Q' if ps == 8 else 'I'
                    out = []
                    for i in range(len(raw) // ssize):
                        b = raw[i * ssize:(i + 1) * ssize]
                        try:
                            nm_ptr = struct.unpack_from(en + pf, b, offs['name'])[0]
                            _nb, nraw = self.reader.block_bytes(nm_ptr)
                            name_b = nraw.split(b'\x00')[0] if nraw else b''
                            dtype = struct.unpack_from(en + 'h', b, offs['data_type'])[0]
                            dom = struct.unpack_from(en + 'b', b, offs['domain'])[0]
                            stor = struct.unpack_from(en + 'b', b, offs['storage_type'])[0]
                            dptr = struct.unpack_from(en + pf, b, offs['data'])[0]
                        except Exception as e:
                            self.warn(f"An attribute could not be read: {e}")
                            continue
                        out.append((name_b, dtype, dom, stor, dptr))
                    return out, arr_off
        pattrs = safe_get(ast, "dna_attributes")
        if isinstance(pattrs, tuple):
            out = []
            for a in pattrs:
                nm = safe_get(a, "name")
                if isinstance(nm, str):
                    nm = nm.encode("utf-8", "replace")
                out.append((bytes(nm) if isinstance(nm, (bytes, bytearray)) else b'',
                            int_val(safe_get(a, "data_type")),
                            int_val(safe_get(a, "domain")),
                            int_val(safe_get(a, "storage_type")),
                            ptr_of(a, "data")))
            return out, None
        return [], None

    def _attr_layers(self, obj, domain):
        """Pseudo layers from the attribute storage (Blender >= 5.0).

        ``domain`` is the old mesh field name (vdata/ldata/pdata/...).
        Meshes are filtered by the matching attribute domain (0=point,
        1=edge, 2=face, 3=corner); for other objects (point clouds ...) all
        attributes are returned and the callers filter by name."""
        ast = safe_get(obj, "attribute_storage")
        if ast is None:
            return []
        entries, arr_off = self._attribute_entries(obj, ast)
        if not entries:
            return []
        dom_map = {"vdata": 0, "edata": 1, "pdata": 2, "ldata": 3, "fdata": 2,
                   "point_data": 0, "curve_data": 4}
        want = dom_map.get(domain)
        is_mesh = safe_get(obj, "totvert") is not None
        counts = {0: int_val(safe_get(obj, "totvert"))
                     or int_val(safe_get(obj, "totpoint")),
                  1: int_val(safe_get(obj, "totedge")),
                  2: int_val(safe_get(obj, "totpoly")),
                  3: int_val(safe_get(obj, "totloop")),
                  4: int_val(safe_get(obj, "curve_size"))}
        out = []
        for e in entries:
            adom = e[2]
            if (is_mesh or want in (0, 4)) and want is not None \
                    and adom != want:
                continue
            out.append(self._make_attr_layer(e, counts.get(adom, 0), arr_off))
        return out

    def _make_attr_layer(self, entry, count, arr_off):
        """Turn an AttributeStorage entry into a pseudo layer: resolve
        AttributeArray/AttributeSingle and expand single values to the
        number of elements of the domain."""
        name_b, dtype, adom, stor, data_ptr = entry
        if data_ptr:
            blk2, raw2, _off2 = self.reader.block_bytes_after(data_ptr, arr_off)
            if raw2 is not None:
                tname2 = self.reader.sdna_type_name(blk2) if blk2 is not None else ""
                offsA = None
                if tname2 in ("AttributeArray", "AttributeSingle"):
                    offsA, _szA = self._sdna_field_offsets(tname2)
                inner = 0
                single = (stor == 1)
                if offsA and 'data' in offsA:
                    ps = self.reader.ptr_size
                    en = self.reader.endian
                    pf = 'Q' if ps == 8 else 'I'
                    try:
                        inner = struct.unpack_from(en + pf, raw2, offsA['data'])[0]
                        if not single and tname2 == "AttributeArray":
                            if 'is_single' in offsA and raw2[offsA['is_single']] != 0:
                                single = True
                            elif 'size' in offsA and \
                                    struct.unpack_from(en + 'q', raw2, offsA['size'])[0] == 1:
                                single = True
                    except Exception:
                        inner = 0
                if inner:
                    if single and count and count > 1:
                        self._expand_single(inner, count)
                    data_ptr = inner
        ltype = _attr_legacy_type(cstr(name_b), adom, dtype)
        return _AttrLayer(bytes(name_b), ltype, data_ptr, adom, dtype)

    def _expand_single(self, ptr, count):
        """Expand a single element (one value for all) to ``count`` elements
        and register it as override."""
        try:
            blk, raw = self.reader.block_bytes(ptr)
            if not raw or len(raw) > 256:
                return
            if len(raw) * count > 268435456:  # at most 256 MB
                return
            self.reader.overrides[ptr] = (blk, raw * count)
        except Exception as e:
            self.warn(f"An attribute could not be read: {e}")

    def _decode_rgba_layer(self, ptr, count, byte_mode):
        """Decode a color layer: float4 (stride>=16) or byte4 (stride==4)."""
        blk, raw = self.reader.block_bytes(ptr)
        if raw is None or count <= 0:
            return None, None
        stride = len(raw) // count
        if byte_mode:
            if stride != 4:
                return None, None
            # Byte colors are stored as sRGB bytes; the bpy setters expect
            # linear values (and encode them back to sRGB bytes), so convert to
            # linear here (exact sRGB formula).
            def _srgb_to_lin(b):
                c = b / 255.0
                return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            out = [round(_srgb_to_lin(c), 6) for c in raw[: count * 4]]
            return [tuple(out[i:i + 4]) for i in range(0, len(out), 4)], "b"
        if stride < 16:
            return None, None
        vals = struct.unpack(self.reader.endian + "f" * (count * 4),
                             raw[: count * 16])
        return [tuple(round(c, 6) for c in vals[i:i + 4])
                for i in range(0, len(vals), 4)], "f"

    def _extract_vertex_groups(self, mesh, totvert):
        """Names and weights of the vertex groups (CD_MDEFORMVERT / old)."""
        names = []
        for vg in listbase_items(safe_get(mesh, "vertex_group_names")):
            names.append(cstr(safe_get(vg, "name")))
        if not names:
            # Old files: the names of the groups are in Object.defbase
            # (indexed once: reading all objects for each mesh is quadratic)
            if self._old_vgroups is None:
                self._old_vgroups = {}
                if any("defbase" in self.bf.index.field_names[f[1]]
                       for st in self.bf.index.structures
                       if self.bf.index.type_names[st[0]] == "Object"
                       for f in st[1]):
                    for _ob in self.list_struct("Object"):
                        self._old_vgroups.setdefault(
                            obj_name(safe_get(_ob, "data")),
                            [cstr(safe_get(vg, "name")) for vg in
                             listbase_items(safe_get(_ob, "defbase"))])
            names.extend(self._old_vgroups.get(obj_name(mesh), ()))
        weights = [[] for _ in range(totvert)] if 0 < totvert <= 5000000 else []
        if not weights:
            return names, weights
        dvert_ptr = 0
        for lay in self._cd_layers(mesh, "vdata"):
            if int_val(safe_get(lay, "type")) == 2:  # CD_MDEFORMVERT
                dvert_ptr = self._layer_data_ptr(lay)
                break
        if not dvert_ptr:
            dvert_ptr = ptr_of(mesh, "dvert")
        if not dvert_ptr:
            return names, weights
        blk, raw = self.reader.block_bytes(dvert_ptr)
        if not raw or len(raw) < 4 * totvert:
            return names, weights
        stride = len(raw) // totvert
        ps = self.reader.ptr_size
        if stride < ps + 8:
            return names, weights
        for i in range(totvert):
            o = i * stride
            dw = struct.unpack_from(self.reader.ptr_fmt, raw, o)[0]
            totw = struct.unpack_from(self.reader.endian + "i", raw, o + ps)[0]
            if not dw or not (0 < totw <= 128):
                continue
            blk2, raw2 = self.reader.block_bytes(dw)
            if not raw2:
                continue
            lst = []
            for j in range(totw):
                if (j + 1) * 8 > len(raw2):
                    break
                nr, w = struct.unpack_from(self.reader.endian + "if", raw2, j * 8)
                if 0 <= nr <= 100000 and w != 0.0:
                    lst.append((nr, w))
            if lst:
                weights[i] = lst
        return names, weights

    def _extract_shape_keys(self, mesh, verts):
        """Shape keys: name, special value and only the changed coordinates."""
        out = []
        key_ptr = ptr_of(mesh, "key")
        if not key_ptr or not verts:
            return out
        key_obj = self.reader.obj_from_addr(key_ptr)
        if key_obj is None:
            return out
        if int_val(safe_get(key_obj, "elemsize")) not in (0, 12):
            return out  # mesh keys only (float3 points)
        blocks = listbase_items(safe_get(key_obj, "block"))
        if len(blocks) <= 1:
            return out
        names = [cstr(safe_get(b, "name")) or "Key" for b in blocks]
        for blk in blocks[1:]:  # the first block is the basis
            nm = cstr(safe_get(blk, "name")) or "Key"
            totelem = int_val(safe_get(blk, "totelem"))
            if totelem != len(verts):
                continue
            data_ptr = ptr_of(blk, "data")
            if not data_ptr:
                continue
            blkraw, raw = self.reader.block_bytes(data_ptr)
            if raw is None or len(raw) < totelem * 12:
                continue
            vals = struct.unpack(self.reader.endian + "f" * (totelem * 3),
                                 raw[: totelem * 12])
            pts = []
            for i in range(totelem):
                co = (vals[3 * i], vals[3 * i + 1], vals[3 * i + 2])
                if tuple(verts[i]) != co:
                    pts.append((i, co))
            out.append({
                "name": nm, "points": pts, "basis": names[0],
                "relative": names[int_val(safe_get(blk, "relative"))]
                if 0 < int_val(safe_get(blk, "relative")) < len(names) else None,
                "mute": bool(int_val(safe_get(blk, "flag")) & 1),
                "vgroup": cstr(safe_get(blk, "vgroup")),
                "value": safe_get(blk, "curval"),
                "slider_min": safe_get(blk, "slidermin"),
                "slider_max": safe_get(blk, "slidermax"),
            })
        return out

    def _extract_mesh_colors(self, mesh, info):
        """Color attributes: type 47 = FLOAT_COLOR, type 17 = BYTE_COLOR."""
        out = []
        seen = set()
        jobs = (("ldata", "CORNER", info["totloop"]),
                ("vdata", "POINT", info["totvert"]),
                ("pdata", "FACE", info["totpoly"]))
        for domain_attr, domain, count in jobs:
            if count <= 0:
                continue
            for lay in self._cd_layers(mesh, domain_attr):
                lname = cstr(safe_get(lay, "name")) or ""
                ltype = int_val(safe_get(lay, "type"))
                if lname.startswith(".") or lname in (
                        "position", "material_index", "sharp_face"):
                    continue
                if ltype not in (17, 47):
                    continue  # BYTE_COLOR / FLOAT_COLOR only
                key = (domain, lname)
                if key in seen:
                    continue
                data, bpp = self._decode_rgba_layer(
                    self._layer_data_ptr(lay), count, ltype == 17)
                if data:
                    seen.add(key)
                    out.append({"name": lname or "Col", "domain": domain,
                                "data": data, "bpp": bpp})
        return out


    def _limit_mesh(self, name, geometry, remaining, totloop, size=None):
        """Reduce one mesh to `remaining` vertices. `size`: number before
        an earlier reduction, for the message."""
        verts, polys, mat_idx, sharp, uv_layers = geometry
        if remaining <= 0:
            self._truncated = True
            self.warn(f"Vertex budget exhausted: mesh '{name}' "
                      f"({len(verts)} verts) was not embedded.")
            verts = None
            polys = None
        elif len(verts) > remaining:
            _orig_n = size or len(verts)
            _reduced_ok = False
            if self.options.get("auto_reduce", True):
                try:
                    verts, polys, mat_idx, sharp, uv_layers = _decimate_geometry(
                        verts, polys, mat_idx, sharp, uv_layers, remaining)
                    _reduced_ok = bool(verts) and len(verts) <= remaining
                except Exception:
                    _reduced_ok = False
            self._truncated = True
            if _reduced_ok:
                self._reduced = True
                self.warn(f"Mesh '{name}': smart-reduced from {_orig_n} to "
                          f"{len(verts)} vertices (look preserved, fewer faces).")
            else:
                self.warn(f"Mesh '{name}' has {_orig_n} vertices; "
                          f"only the first {remaining} were embedded.")
                verts = verts[:remaining]
                if polys:
                    polys = [p for p in polys if all(v < remaining for v in p)]
                    if mat_idx:
                        mat_idx = mat_idx[: len(polys)] if polys else None
                    if sharp:
                        sharp = sharp[: len(polys)] if polys else None
                if uv_layers:
                    uv_layers = [(n, uv[: totloop]) for n, uv in uv_layers]
        return verts, polys, mat_idx, sharp, uv_layers

    def reduce_meshes(self, target):
        """Fit the extracted meshes into `target` vertices in total. Can be
        called repeatedly; continues from the last result if possible,
        because reducing a large mesh takes several seconds."""
        if self._full_meshes is None:
            self._full_meshes = dict(self.meshes)
            self._full_warnings = list(self.warnings)
        self.warnings = list(self._full_warnings)
        self._truncated = self._reduced = False
        sizes = {n: len(m["verts"]) for n, m in self._full_meshes.items()
                 if m["verts"]}
        caps = _vertex_shares(list(sizes.items()), target)
        keys = ("verts", "polys", "material_indices", "sharp_face",
                "uv_layers")
        self.total_verts = self.total_polys = 0
        for name, full in self._full_meshes.items():
            info = self.meshes[name]
            if name in caps and caps[name] < sizes[name]:
                if len(info["verts"] or ()) < caps[name]:
                    info = full
                geometry = self._limit_mesh(
                    name, [info[k] for k in keys], caps[name],
                    full["totloop"], sizes[name])
                info = {**full, **dict(zip(keys, geometry))}
            else:
                info = full
            self.meshes[name] = info
            self.total_verts += len(info["verts"] or ())
            self.total_polys += len(info["polys"] or ())

    def drop(self, what):
        """Leave out a kind of content in the next generate_code()."""
        self.options[what] = False
        if what == "include_nodes":
            for info in [*self.materials.values(), *self.worlds.values(),
                         *self.lamps.values()]:
                info["nodetree"] = {"nodes": [], "links": []}

    def _extract_edges(self, mesh, info):
        """Loose edges and data of single edges:
        {"loose": [pair], "data": {name: {pair: value}}}"""
        count = info["totedge"]
        if count <= 0:
            return None
        pairs, data = None, {}

        def flags(name, values):
            hit = {p: True for p, v in zip(pairs, values) if v}
            if hit:
                data[name] = hit
        layers = self._cd_layers(mesh, "edata")
        for lay in layers:
            if cstr(safe_get(lay, "name")) == ".edge_verts":
                _b, raw = self.reader.block_bytes(self._layer_data_ptr(lay))
                if raw and len(raw) >= count * 8:
                    v = struct.unpack(self.reader.endian + "%di" % (count * 2),
                                      raw[:count * 8])
                    pairs = [(min(a, b), max(a, b))
                             for a, b in zip(v[::2], v[1::2])]
        if pairs is None:  # up to Blender 3.5
            _b, raw = self.reader.block_bytes(ptr_of(mesh, "medge"))
            offs, size = self._sdna_field_offsets("MEdge")
            if not raw or not offs or len(raw) < count * size:
                return None
            en = self.reader.endian
            rows = range(0, count * size, size)
            pairs = [tuple(sorted(struct.unpack_from(
                en + "ii", raw, o + offs["v1"]))) for o in rows]
            bits = [struct.unpack_from(en + "h", raw, o + offs["flag"])[0]
                    for o in rows]
            flags("use_seam", [b & 4 for b in bits])
            flags("use_edge_sharp", [b & 512 for b in bits])
            for field, name in (("crease", "crease_edge"),
                                ("bweight", "bevel_weight_edge")):
                if field in offs:
                    hit = {p: (raw[o + offs[field]]) / 255.0
                           for p, o in zip(pairs, rows) if raw[o + offs[field]]}
                    if hit:
                        data[name] = hit
        for name, kind, values in self._plain_attributes(mesh, "edata", count):
            if name in ("sharp_edge", "uv_seam"):
                flags("use_edge_sharp" if name == "sharp_edge" else "use_seam",
                      values)
                continue
            if kind == "FLOAT_VECTOR":
                values = list(zip(values[::3], values[1::3], values[2::3]))
            elif kind not in ("FLOAT", "INT", "BOOLEAN"):
                continue
            hit = {p: v for p, v in zip(pairs, values)
                   if (any(v) if isinstance(v, tuple) else v)}
            if hit:
                data[name] = hit
        used = set()
        for poly in info["polys"] or []:
            prev = poly[-1]
            for v in poly:
                used.add((v, prev) if v < prev else (prev, v))
                prev = v
        loose = [p for p in pairs if p not in used] if len(used) != count else []
        return {"loose": loose, "data": data} if loose or data else None

    def _plain_attributes(self, mesh, domain, count):
        """[(name, bpy type, flat values)] of the generic attributes that no
        other function reads."""
        kinds = {10: ("FLOAT", "f", 1), 11: ("INT", "i", 1),
                 48: ("FLOAT_VECTOR", "f", 3), 49: ("FLOAT2", "f", 2),
                 50: ("BOOLEAN", "?", 1), 45: ("INT8", "b", 1)}
        storage = {0: 50, 1: 45, 3: 11, 5: 10, 6: 49, 7: 48}
        out = []
        for lay in self._cd_layers(mesh, domain):
            name = cstr(safe_get(lay, "name"))
            if name == ".uv_seam":  # until Blender 4.5
                name = "uv_seam"
            if not name or name[0] == "." or name in (
                    "position", "material_index", "sharp_face"):
                continue
            code = int_val(safe_get(lay, "type"))
            if isinstance(lay, _AttrLayer):
                if code == 2:
                    continue
                code = storage.get(lay.data_type, -lay.data_type)
            if code in (2, 17, 47, -9, -10) or (code == 49 and domain == "ldata"):
                continue  # vertex groups, colors, UV maps: read elsewhere
            if code not in kinds:
                if isinstance(lay, _AttrLayer) or code >= 42:
                    self.warn(f"Mesh '{obj_name(mesh)}': attribute '{name}' "
                              "has a type that is not exported.")
                continue
            kind, char, dim = kinds[code]
            n = count * dim
            _b, raw = self.reader.block_bytes(self._layer_data_ptr(lay))
            size = n * struct.calcsize(char)
            if raw and len(raw) >= size:
                out.append((name, kind, struct.unpack(
                    self.reader.endian + "%d%s" % (n, char), raw[:size])))
        return out

    def _active_layers(self, mesh):
        """Properties that choose the active and the rendered layer."""
        found = {}
        for prop, field in (
                ("active_uv", "active_uv_map_attribute"),
                ("render_uv", "default_uv_map_attribute"),
                ("active_color", "active_color_attribute"),
                ("render_color", "default_color_attribute")):
            name = safe_get(mesh, field)
            if isinstance(name, bytes) and cstr(name):
                found[prop] = cstr(name)
        if "active_uv" not in found:  # before Blender 5.0
            maps = [lay for lay in self._cd_layers(mesh, "ldata")
                    if int_val(safe_get(lay, "type")) in (16, 49)]
            if maps:
                for prop, field in (("active_uv", "active"),
                                    ("render_uv", "active_rnd")):
                    i = int_val(safe_get(maps[0], field))
                    found[prop] = cstr(safe_get(
                        maps[i if i < len(maps) else 0], "name"))
        return found

    def extract_mesh(self, mesh):
        name = obj_name(mesh) or "Mesh"
        if name in self.meshes:
            return self.meshes[name]
        info = {
            "name": name,
            "totvert": int_val(safe_get(mesh, "totvert")),
            "totpoly": int_val(safe_get(mesh, "totpoly")) or int_val(safe_get(mesh, "totface")),
            "totedge": int_val(safe_get(mesh, "totedge")),
            "totloop": int_val(safe_get(mesh, "totloop")) or int_val(safe_get(mesh, "totface")) * 4,
            "verts": None, "polys": None,
            "material_indices": None, "uv_layers": [],
            "sharp_face": None, "materials": [],
            "vertex_groups": [], "vgroup_weights": [],
            "shape_keys": [], "color_attributes": [],
            "edges": None, "attributes": [],
            "key_action": None, "key_drivers": [], "key_nla": [],
            "active": self._active_layers(mesh), "fields": texture_space(mesh),
            "idprops": self.extract_idprops(safe_get(mesh, "id")),
            "fake_user": has_fake_user(mesh),
        }
        # Material slots (Mesh.mat, ** pointer array)
        totcol = int_val(safe_get(mesh, "totcol"))
        mat_ptr = ptr_of(mesh, "mat")
        if mat_ptr and totcol > 0:
            for p in self.reader.decode_ptr_array(mat_ptr, totcol):
                info["materials"].append(self.reader.name_from_ptr(p))
        elif mat_ptr:
            # totcol can be 0 although slots exist: use the block size
            blk, raw = self.reader.block_bytes(mat_ptr)
            if raw:
                n = len(raw) // self.reader.ptr_size
                for p in self.reader.decode_ptr_array(mat_ptr, n):
                    info["materials"].append(self.reader.name_from_ptr(p))
        self.meshes[name] = info

        if not self.options.get("embed_geometry", True):
            return info

        # --- Attributes (CustomData layers) ---
        verts = None
        corners = None
        offsets = None
        mat_idx = None
        sharp = None
        uv_layers = []
        for lay in self._cd_layers(mesh, "vdata"):
            lname = cstr(safe_get(lay, "name"))
            if lname == "position":
                verts = self._decode_float_layer(
                    self._layer_data_ptr(lay), info["totvert"])
        for lay in self._cd_layers(mesh, "ldata"):
            lname = cstr(safe_get(lay, "name"))
            ptr = self._layer_data_ptr(lay)
            if lname in (".corner_vert", "corner_vert"):
                corners = self._decode_int_layer(ptr, info["totloop"])
            elif int_val(safe_get(lay, "type")) == 49 and not lname.startswith("."):
                uv = self._decode_vec2_layer(ptr, info["totloop"])
                if uv:
                    uv_layers.append((lname, uv))
            elif int_val(safe_get(lay, "type")) == 16:
                # MLoopUV (Blender 2.63 to 3.4): float uv[2], int flag
                _blk, raw = self.reader.block_bytes(ptr)
                if raw and len(raw) == info["totloop"] * 12:
                    uv_layers.append((lname, [
                        struct.unpack_from(self.reader.endian + "2f", raw, o)
                        for o in range(0, len(raw), 12)]))
        for lay in self._cd_layers(mesh, "pdata"):
            lname = cstr(safe_get(lay, "name"))
            ptr = self._layer_data_ptr(lay)
            if lname == "material_index":
                mat_idx = self._decode_int_layer(ptr, info["totpoly"])
            elif lname == "sharp_face":
                blk, raw = self.reader.block_bytes(ptr)
                if raw is not None:
                    sharp = list(raw[: info["totpoly"]])
        off_ptr = ptr_of(mesh, "poly_offset_indices")
        if off_ptr and info["totpoly"] > 0:
            offsets = self._decode_int_layer(off_ptr, info["totpoly"] + 1, stride=4)

        # --- Fallback: before Blender 4.x (mvert/mloop/mpoly) ---
        if verts is None and ptr_of(mesh, "mvert"):
            blk, raw = self.reader.block_bytes(ptr_of(mesh, "mvert"))
            if raw and info["totvert"]:
                stride = len(raw) // info["totvert"]
                verts = []
                for i in range(info["totvert"]):
                    o = i * stride
                    verts.append(struct.unpack_from(
                        self.reader.endian + "fff", raw, o))
        if corners is None and ptr_of(mesh, "mloop"):
            corners = self._decode_int_layer(
                ptr_of(mesh, "mloop"), info["totloop"])
        if offsets is None and ptr_of(mesh, "mpoly") and info["totpoly"]:
            blk, raw = self.reader.block_bytes(ptr_of(mesh, "mpoly"))
            if raw:
                stride = len(raw) // info["totpoly"]
                _mat_fmt = self.reader.endian + "h"
                _mat_off = 8
                try:
                    _idx = self.bf.index
                    for _st in _idx.structures:
                        if _idx.type_names[_st[0]] == "MPoly":
                            _tn = _idx.type_names[_st[1][2].index_type]
                            _mat_fmt = self.reader.endian + (
                                "h" if _tn in ("short", "int16_t") else "i")
                            break
                except Exception:
                    pass
                offsets = []
                mpoly_mat = []
                if sharp is None and stride >= 12:
                    # MPoly.flag bit 0 = smooth
                    sharp = [0 if raw[i * stride + 10] & 1 else 1
                             for i in range(info["totpoly"])]
                for i in range(info["totpoly"]):
                    o = i * stride
                    ls, tl = struct.unpack_from(self.reader.endian + "ii", raw, o)
                    mi = struct.unpack_from(_mat_fmt, raw, o + _mat_off)[0]
                    offsets.append(ls)
                    mpoly_mat.append(mi)
                last_start = offsets[-1] if offsets else 0
                # read totloop of the last polygon from MPoly
                if info["totpoly"]:
                    o = (info["totpoly"] - 1) * stride
                    _, tl_last, _ = struct.unpack_from(
                        self.reader.endian + "iii", raw, o)
                    offsets.append(last_start + tl_last)
                if mat_idx is None and any(mpoly_mat):
                    mat_idx = mpoly_mat

        # --- Very old meshes (before Blender 2.63): MFace quads ---
        mface_polys = None
        if corners is None and ptr_of(mesh, "mface") and info["totpoly"]:
            blk2, raw2 = self.reader.block_bytes(ptr_of(mesh, "mface"))
            if raw2 and len(raw2) >= info["totpoly"] * 20:
                stride2 = len(raw2) // info["totpoly"]
                mface_polys = []
                mf_mat = []
                mf_sharp = []
                mf_index = []
                for i in range(info["totpoly"]):
                    o = i * stride2
                    vs = struct.unpack_from(self.reader.endian + "iiii", raw2, o)
                    if vs[3] == 0:  # triangle
                        vs = vs[:3]
                    poly = []
                    for v in vs:
                        if not poly or poly[-1] != v:
                            poly.append(v)
                    if len(poly) >= 3:
                        mface_polys.append(poly)
                        mf_index.append(i)
                        mf_mat.append(struct.unpack_from(
                            self.reader.endian + "h", raw2, o + 16)[0])
                        mf_sharp.append(0 if raw2[o + 19] & 1 else 1)
                if sharp is None:
                    sharp = mf_sharp
                if mat_idx is None and any(mf_mat):
                    mat_idx = mf_mat
                for lay in self._cd_layers(mesh, "fdata"):
                    if int_val(safe_get(lay, "type")) != 5:  # MTFace
                        continue
                    _blk, raw = self.reader.block_bytes(
                        self._layer_data_ptr(lay))
                    size = len(raw or b"") // info["totpoly"]
                    if size >= 32:
                        uv_layers.append((cstr(safe_get(lay, "name")), [
                            struct.unpack_from(self.reader.endian + "2f", raw,
                                               i * size + corner * 8)
                            for i, poly in zip(mf_index, mface_polys)
                            for corner in range(len(poly))]))

        polys = None
        if mface_polys is not None:
            polys = mface_polys
        elif corners is not None and offsets is not None:
            polys = []
            if len(corners) > 100000 and min(corners) >= 0 \
                    and max(corners) < info["totvert"]:
                # one number object per vertex instead of one per corner
                corners = list(map(list(range(info["totvert"])).__getitem__,
                                   corners))
            for i in range(info["totpoly"]):
                a, b = offsets[i], offsets[i + 1]
                if 0 <= a <= b <= len(corners):
                    polys.append(list(corners[a:b]))
        elif corners is not None and info["totpoly"]:
            # Assume equal faces: totloop/totpoly per face (last resort)
            per = info["totloop"] // max(1, info["totpoly"]) if info["totpoly"] else 0
            if per:
                polys = [list(corners[i * per:(i + 1) * per])
                         for i in range(info["totpoly"])]

        if sharp is None and polys:
            # Files without a "sharp_face" attribute: every face is smooth
            sharp = [0] * len(polys)

        # --- Optional: weld duplicate vertices ---
        if verts and self.options.get("weld"):
            try:
                _before = len(verts)
                verts, polys, mat_idx, sharp, uv_layers = _weld_geometry(
                    verts, polys, mat_idx, sharp, uv_layers)
                if len(verts) < _before:
                    self.warn(f"Mesh '{name}': welded {_before - len(verts)} "
                              f"duplicate vertices.")
            except Exception as e:
                self.warn(f"Mesh '{name}': duplicate vertices could not be welded: {e}")

        if verts:
            _caps = getattr(self, "_mesh_caps", None)
            max_verts = int(self.options.get("max_verts", 100000000))
            if _caps is not None:
                remaining = int(_caps.get(name, len(verts)))
            elif max_verts >= 100000000:
                remaining = len(verts)
            else:
                remaining = max_verts - self._verts_budget_used
            verts, polys, mat_idx, sharp, uv_layers = self._limit_mesh(
                name, (verts, polys, mat_idx, sharp, uv_layers), remaining,
                info["totloop"])
            self._verts_budget_used += len(verts or ())

        info["verts"] = verts
        info["polys"] = polys
        info["uv_layers"] = uv_layers if verts else []
        if mat_idx and any(mat_idx):
            info["material_indices"] = mat_idx
        if sharp is not None:
            info["sharp_face"] = sharp
        # Vertex groups, shape keys and color attributes only with complete
        # geometry (the indices no longer fit reduced geometry)
        if verts and len(verts) == info["totvert"]:
            try:
                info["edges"] = self._extract_edges(mesh, info)
            except Exception as e:
                self.warn(f"Mesh '{name}': edges could not be read ({e}).")
            if len(polys or []) == info["totpoly"]:
                for dom, field, cnt in (("POINT", "vdata", info["totvert"]),
                                        ("FACE", "pdata", info["totpoly"]),
                                        ("CORNER", "ldata", info["totloop"])):
                    info["attributes"] += [
                        (dom,) + a for a in
                        self._plain_attributes(mesh, field, cnt)]
            try:
                _gn, _gw = self._extract_vertex_groups(mesh, info["totvert"])
                info["vertex_groups"] = _gn
                info["vgroup_weights"] = _gw
            except Exception as e:
                self.warn(f"Mesh '{name}': vertex groups could not be read ({e}).")
            try:
                info["color_attributes"] = self._extract_mesh_colors(mesh, info)
            except Exception as e:
                self.warn(f"Mesh '{name}': color attributes could not be read ({e}).")
            try:
                info["shape_keys"] = self._extract_shape_keys(mesh, verts)
            except Exception as e:
                self.warn(f"Mesh '{name}': shape keys could not be read ({e}).")
            try:
                _kp = ptr_of(mesh, "key")
                _kobj = self.reader.obj_from_addr(_kp) if _kp else None
                _kadt = safe_get(_kobj, "adt") if _kobj is not None else None
                if _kadt is not None:
                    if ptr_of(_kadt, "action"):
                        _aobj = self.reader.obj_from_addr(ptr_of(_kadt, "action"))
                        info["key_action"] = obj_name(_aobj)
                        info["key_slot"] = int_val(safe_get(_kadt, "slot_handle"))
                    if self.options.get("include_animation", True):
                        info["key_drivers"] = self.extract_drivers(_kadt)
                        info["key_nla"] = self._extract_nla(_kadt)
            except Exception as e:
                self.warn(f"Mesh '{name}': shape key animation could not be read ({e}).")
        if verts:
            self.total_verts += len(verts)
        if polys:
            self.total_polys += len(polys)
        return info

    # -- Curves ---------------------------------------------------------------
    def extract_curve(self, curve):
        name = obj_name(curve) or "Curve"
        if name in self.curves:
            return self.curves[name]
        ctype_int = int_val(safe_get(curve, "type"))
        ctype = OBJ_TYPE_MAP.get(ctype_int, "CURVE")
        info = {
            "name": name, "bpy_type": ctype, "type_int": ctype_int,
            "splines": [], "body": None,
            "fields": [f for f in read_mapped("CURVE/" + ctype, curve)
                       if f[0] != "use_auto_texspace"] + texture_space(curve),
            "profile": self._bevel_profile(safe_get(curve, "bevel_profile"))
            if int_val(safe_get(curve, "bevel_mode")) == 2 else None,
            "anim": self._extract_anim(curve), "fake_user": has_fake_user(curve),
            "props": simple_props(curve, skip=("id", "adt", "ipo", "key")),
            "idprops": self.extract_idprops(safe_get(curve, "id")),
            "materials": [],
        }
        # Material slots of the curve
        totcol = int_val(safe_get(curve, "totcol"))
        if ptr_of(curve, "mat") and totcol > 0:
            for p in self.reader.decode_ptr_array(ptr_of(curve, "mat"), totcol):
                info["materials"].append(self.reader.name_from_ptr(p))
        # Text of a text object
        body_ptr = ptr_of(curve, "str")
        if body_ptr:
            b_obj = self.reader.obj_from_addr(body_ptr)
            if isinstance(b_obj, (bytes, bytearray)):
                info["body"] = cstr(bytes(b_obj))
        if info["body"] is None:
            bval = safe_get(curve, "body")
            if isinstance(bval, (bytes, bytearray)):
                info["body"] = cstr(bytes(bval))
        if ctype != "FONT" and int_val(safe_get(curve, "flag")) & 1:
            # The same two bits mean something else on 3D curves.
            fill = {0: "FULL", 2: "FRONT", 4: "BACK", 6: "HALF"}.get(
                int_val(safe_get(curve, "flag")) & 6)
            info["fields"] = [f for f in info["fields"] if f[0] != "fill_mode"]
            if fill and fill != "FULL":
                info["fields"].append(("fill_mode", fill))
        # Splines (the field is called 'nurb')
        for sp in listbase_items(safe_get(curve, "nurb")):
            sinfo = {
                "type_int": int_val(safe_get(sp, "type")),
                "orderu": int_val(safe_get(sp, "orderu")),
                "orderv": int_val(safe_get(sp, "orderv")),
                "flagu": int_val(safe_get(sp, "flagu")),
                "flagv": int_val(safe_get(sp, "flagv")),
                "pntsu": int_val(safe_get(sp, "pntsu"), 1),
                "pntsv": int_val(safe_get(sp, "pntsv"), 1),
                "mat_nr": int_val(safe_get(sp, "mat_nr")),
                "fields": read_mapped("SPLINE", sp),
                "points": [],
            }
            bt = safe_get(sp, "bezt")
            if bt is not None and as_list(bt):
                sinfo["kind"] = "BEZIER"
                for k in as_list(bt):
                    vec = safe_get(k, "vec") or ()
                    if len(vec) >= 9:
                        sinfo["points"].append({
                            "co": tuple(vec[3:6]),
                            "hl": tuple(vec[0:3]),
                            "hr": tuple(vec[6:9]),
                            "h1": int_val(safe_get(k, "h1")),
                            "h2": int_val(safe_get(k, "h2")),
                            "radius": safe_get(k, "radius"),
                            "tilt": safe_get(k, "tilt"),
                        })
            else:
                bp = safe_get(sp, "bp")
                if bp is not None and as_list(bp):
                    sinfo["kind"] = SPLINE_TYPE_MAP.get(sinfo["type_int"], "POLY")
                    for k in as_list(bp):
                        vec = safe_get(k, "vec") or safe_get(k, "co") or ()
                        sinfo["points"].append({
                            "co": tuple(vec[:4]) if vec else (0, 0, 0, 1),
                            "radius": safe_get(k, "radius"),
                            "tilt": safe_get(k, "tilt"),
                        })
                else:
                    sinfo["kind"] = SPLINE_TYPE_MAP.get(sinfo["type_int"], "POLY")
            info["splines"].append(sinfo)
        if ctype == "FONT":
            self._extract_text_format(curve, info)
        else:
            info["keys"] = self._extract_curve_keys(curve, [
                12 if sp["kind"] == "BEZIER" else 6
                for sp in info["splines"] for _p in sp["points"]])
        self.curves[name] = info
        return info

    def _extract_text_format(self, curve, info):
        """Fonts, text boxes and the format of single characters."""
        for prop, field in (("font", "vfont"), ("font_bold", "vfontb"),
                            ("font_italic", "vfonti"),
                            ("font_bold_italic", "vfontbi")):
            font = safe_get(curve, field)
            if font is not None and cstr(_stored_value(
                    font, "filepath|name") or b"") != "<builtin>":
                info["fields"].append((prop, DataRef("VFont", obj_name(font))))
        boxes = as_list(safe_get(curve, "tb"))
        info["boxes"] = [tuple(safe_get(b, f) or 0.0 for f in "xywh") for b in
                         boxes[:max(1, int_val(safe_get(curve, "totbox")))]]
        _b, raw = self.reader.block_bytes(ptr_of(curve, "strinfo"))
        offs, size = self._sdna_field_offsets("CharInfo")
        text = info["body"] or ""
        info["format"] = []
        if not raw or not offs or not size:
            return
        en, last = self.reader.endian, (0, (), 0, 0.0)
        for i in range(min(len(text), len(raw) // size)):
            at = i * size
            kern = struct.unpack_from(  # an integer in old files
                en + ("f" if offs["mat_nr"] - offs["kern"] >= 4 else "h"),
                raw, at + offs["kern"])[0]
            mat = struct.unpack_from(en + "h", raw, at + offs["mat_nr"])[0]
            flag = raw[at + offs["flag"]]
            style = tuple(name for name, bit in (
                ("use_bold", 1), ("use_italic", 2), ("use_underline", 4),
                ("use_small_caps", 16)) if flag & bit)
            if (style, mat, kern) == last[1:]:
                continue
            if last[1:] != ((), 0, 0.0):
                info["format"].append((last[0], i) + last[1:])
            last = (i, style, mat, kern)
        if last[1:] != ((), 0, 0.0):
            info["format"].append((last[0], len(text)) + last[1:])

    # -- Node trees (material / world) ----------------------------------------
    def _socket_default(self, sock):
        stype = int_val(safe_get(sock, "type"))
        resolved = None
        for fname in ("default_value", "socket_data", "storage"):
            if ptr_of(sock, fname):
                resolved = safe_get(sock, fname)
                break
        if resolved is None:
            return None
        if isinstance(resolved, (bytes, bytearray)):
            raw = bytes(resolved)
            e = self.reader.endian
            try:
                if stype == 0 and len(raw) >= 8:  # Float: subtype, value
                    return struct.unpack_from(e + "f", raw, 4)[0]
                if stype == 1 and len(raw) >= 20:  # Vector
                    vals = struct.unpack_from(e + "ffff", raw, 4)
                    dim = 3
                    if len(raw) >= 56:
                        dim = struct.unpack_from(e + "i", raw, 52)[0] or 3
                    return tuple(vals[:max(1, min(4, dim))])
                if stype == 2 and len(raw) >= 16:  # RGBA
                    return struct.unpack_from(e + "ffff", raw, 0)
                if stype == 4:  # Bool
                    return bool(raw[4] if len(raw) > 4 else raw[0])
                if stype == 6 and len(raw) >= 8:  # Int
                    return struct.unpack_from(e + "i", raw, 4)[0]
            except Exception:
                return None
            return None
        # object (ValueFloat / ValueVector / ...)
        v = safe_get(resolved, "value")
        if stype in (8, 9, 11, 12, 13):  # Object, Image, Collection, ...
            return data_ref(v)
        if stype == 7:  # String
            return cstr(v) if isinstance(v, (bytes, bytearray)) else None
        if stype == 14:  # Rotation
            v = safe_get(resolved, "value_euler")
        if stype == 15:  # Menu: only the number is stored, not the identifier
            return None
        if v is None:
            v = safe_get(resolved, "val")
        if isinstance(v, tuple):
            if stype == 1:
                dim = int_val(safe_get(resolved, "dimensions"), 3)
                if dim in (2, 3, 4):
                    v = tuple(v[:dim])
            return tuple(float(x) for x in v)
        if isinstance(v, (int, float)):
            if stype == 4:
                return bool(v)
            return float(v) if stype == 0 else v
        return simple_scalar(v)

    def extract_grease_pencil(self, gp):
        """Read Grease Pencil data: v3 (Blender >= 5.0, CurvesGeometry in
        drawings) and v2 (bGPdata with lists of layers, frames, strokes)."""
        name = obj_name(gp) or "GreasePencil"
        info = {"name": name, "version": 3, "layers": [], "drawings": [],
                "materials": []}
        arr_ptr = ptr_of(gp, "drawing_array")
        if arr_ptr:
            # ---- v3 ----
            info["version"] = 3
            arr_size = int_val(safe_get(gp, "drawing_array_size"), 0)
            for _a in self.reader.decode_ptr_array(arr_ptr, arr_size):
                _drw = self.reader.obj_from_addr(_a)
                _geo = safe_get(_drw, "geometry") if _drw is not None else None
                _pts = []
                _matidx = None
                _strokes = []
                if _geo is not None:
                    _psize = int_val(safe_get(_geo, "point_size"), 0)
                    _csize = int_val(safe_get(_geo, "curve_size"), 0)
                    for _lay in self._cd_layers(_geo, "point_data"):
                        if cstr(safe_get(_lay, "name")) == "position":
                            _pts = self._decode_float_layer(
                                self._layer_data_ptr(_lay), _psize) or []
                    for _lay in self._cd_layers(_geo, "curve_data"):
                        if cstr(safe_get(_lay, "name")) == "material_index":
                            _matidx = self._decode_int_layer(
                                self._layer_data_ptr(_lay), _csize)
                    _offp = ptr_of(_geo, "curve_offsets")
                    _offs = []
                    if _offp:
                        _offs = self._decode_int_layer(_offp, _csize + 1,
                                                       stride=4) or []
                    if len(_offs) >= 2:
                        _strokes = [max(0, _offs[i + 1] - _offs[i])
                                    for i in range(len(_offs) - 1)]
                    elif _psize:
                        _strokes = [_psize]
                info["drawings"].append({
                    "points": [tuple(p[:3]) for p in _pts],
                    "strokes": _strokes,
                    "material_index": _matidx,
                })
            _matp = ptr_of(gp, "material_array")
            _matsz = int_val(safe_get(gp, "material_array_size"), 0)
            if _matp and _matsz:
                for _mp in self.reader.decode_ptr_array(_matp, _matsz):
                    info["materials"].append(
                        self.reader.name_from_ptr(_mp) if _mp else None)

            def _walk_layer_node(_node, _depth=0):
                if _node is None or _depth > 8:
                    return
                _fs = safe_get(_node, "frames_storage")
                if _fs is not None:
                    _base = safe_get(_node, "base")
                    _lname = cstr(safe_get(_base, "name")) or "Layer"
                    _frames = []
                    _sz = int_val(safe_get(_fs, "size"), 0)
                    _kp = ptr_of(_fs, "keys")
                    _vp = ptr_of(_fs, "values")
                    if _sz and _kp and _vp:
                        _keys = self._decode_int_layer(_kp, _sz, stride=4) or []
                        # values is an array of GreasePencilFrame structs
                        # (drawing_index = first int field), not of pointers.
                        _dis = []
                        _blk, _raw = self.reader.block_bytes(_vp)
                        if _raw:
                            _stride = max(4, len(_raw) // _sz)
                            for _i in range(_sz):
                                try:
                                    _dis.append(struct.unpack_from(
                                        self.reader.endian + "i", _raw,
                                        _i * _stride)[0])
                                except Exception:
                                    _dis.append(-1)
                        for _i, _k in enumerate(_keys):
                            _di = _dis[_i] if _i < len(_dis) else -1
                            _frames.append((int(_k), int(_di)))
                    info["layers"].append({"name": _lname, "frames": _frames})
                else:
                    for _ch in listbase_items(safe_get(_node, "children")):
                        _walk_layer_node(_ch, _depth + 1)

            _root = safe_get(gp, "root_group_ptr")
            if _root is not None:
                _walk_layer_node(_root)
                # The root group itself makes no layer entry (only its
                # children); if the root is a layer, it falls through.
            if not info["layers"] and info["drawings"]:
                info["layers"] = [{"name": "Layer",
                                   "frames": [(1, 0)]}]
        else:
            # ---- v2 (old) ----
            info["version"] = 2
            _matp = ptr_of(gp, "mat")
            _totcol = int_val(safe_get(gp, "totcol"), 0)
            if _matp and _totcol:
                for _mp in self.reader.decode_ptr_array(_matp, _totcol):
                    info["materials"].append(
                        self.reader.name_from_ptr(_mp) if _mp else None)
            for _lay in listbase_items(safe_get(gp, "layers")):
                _lname = cstr(safe_get(_lay, "info")) or "Layer"
                _frames = []
                for _fr in listbase_items(safe_get(_lay, "frames")):
                    _fno = int_val(safe_get(_fr, "framenum"), 1)
                    _strokes = []
                    for _st in listbase_items(safe_get(_fr, "strokes")):
                        _tot = int_val(safe_get(_st, "totpoints"), 0)
                        _pts = []
                        _prs = []
                        _pp = ptr_of(_st, "points")
                        if _pp and _tot:
                            _blk, _raw = self.reader.block_bytes(_pp)
                            if _raw:
                                _stride = max(4, len(_raw) // _tot)
                                for _i in range(_tot):
                                    _o = _i * _stride
                                    try:
                                        _x, _y, _z, _pr = struct.unpack_from(
                                            self.reader.endian + "ffff",
                                            _raw, _o)
                                    except Exception:
                                        break
                                    _pts.append((_x, _y, _z))
                                    _prs.append(_pr)
                        _strokes.append({
                            "points": _pts,
                            "pressure": _prs,
                            "mat_nr": int_val(safe_get(_st, "mat_nr"), 0),
                        })
                    _frames.append({"frame": _fno, "strokes": _strokes})
                info["layers"].append({"name": _lname, "frames_v2": _frames})
        self.gp_data[name] = info
        return info

    def _collect_node_groups(self):
        """Read every node group that a material, world, light, modifier or
        another group uses."""
        self.node_groups = {}
        wanted = []
        trees = [m["nodetree"] for m in self.materials.values()]
        trees += [w["nodetree"] for w in self.worlds.values()]
        trees += [lamp["nodetree"] for lamp in self.lamps.values()]
        for info in self.objects_info:
            for mod in info.get("modifiers", []):
                wanted.append((mod.get("refs") or {}).get("node_group"))
        for scene in self.scenes_info:
            comp = scene.get("compositor") or {}
            wanted.append(comp.get("group"))
            trees += [comp["tree"]] if comp.get("tree") else []

        def used_by(tree):
            return [n.get("group") for n in tree.get("nodes", [])]
        for tree in trees:
            wanted += used_by(tree)
        blocks = {}
        for cls in ("bNodeTree", "NodeTree"):
            for nt in self.list_struct(cls):
                name = obj_name(nt)
                blocks.setdefault(name, nt)
                if has_fake_user(nt):
                    wanted.append(name)
        while wanted:
            name = wanted.pop()
            if not name or name in self.node_groups or name not in blocks:
                continue
            tree = self.extract_nodetree(blocks[name])
            tree["fake_user"] = has_fake_user(blocks[name])
            self.node_groups[name] = tree
            wanted += used_by(tree)

    def _extract_anim(self, block):
        """Action and drivers of a data-block, None if it has neither."""
        adt = safe_get(block, "adt")
        if adt is None or not self.options.get("include_animation", True):
            return None
        action = self.reader.obj_from_addr(ptr_of(adt, "action")) \
            if ptr_of(adt, "action") else None
        drivers = self.extract_drivers(adt)
        nla = self._extract_nla(adt)
        if action is None and not drivers and not nla:
            return None
        return {"action": obj_name(action),
                "slot": int_val(safe_get(adt, "slot_handle")),
                "drivers": drivers, "nla": nla}

    def _extract_curve_mapping(self, mapping):
        """CurveMapping (RGB Curves, Float Curve ...) as point lists."""
        curves = []
        for cm in as_list(safe_get(mapping, "cm")):
            pts = []
            for p in as_list(safe_get(cm, "curve")):
                x, y = safe_get(p, "x"), safe_get(p, "y")
                if isinstance(x, float) and isinstance(y, float):
                    flag = int_val(safe_get(p, "flag"))
                    pts.append((x, y, "VECTOR" if flag & 2 else
                                "AUTO_CLAMPED" if flag & 4 else "AUTO"))
            curves.append(pts)
        while curves and not curves[-1]:
            curves.pop()
        return curves

    @staticmethod
    def _curve_mapping_props(mapping):
        """Settings of a CurveMapping that differ from those of a new one."""
        flag, props = int_val(safe_get(mapping, "flag"), 17), {}
        if not flag & 1:
            props["use_clip"] = False
        if not flag & 16:
            props["extend"] = "HORIZONTAL"
        clip = safe_get(mapping, "clipr")
        for i, axis in enumerate("xy"):
            for end, default in (("min", 0.0), ("max", 1.0)):
                value = safe_get(clip, axis + end)
                if isinstance(value, float) and value != default:
                    props[f"clip_{end}_{axis}"] = value
        for name, default in (("black", 0.0), ("white", 1.0)):
            value = safe_get(mapping, name)
            if isinstance(value, tuple) and any(v != default for v in value):
                props[name + "_level"] = value[:3]
        return props

    def _curve_maps(self, key, struct):
        """Curves that belong to the settings of a data-block or modifier:
        [(RNA name, points, settings)]."""
        out = []
        for attr, path, switch in CURVE_MAPS.get(key, ()):
            found = struct
            for part in path.split("."):
                found = safe_get(found, part)
            if found is None:
                continue
            name, value = switch
            now = dict(read_mapped(key, struct)).get(name)
            if (now[0] if isinstance(now, tuple) else now) not in value:
                continue  # not in use
            out.append((attr, self._extract_curve_mapping(found),
                        self._curve_mapping_props(found)))
        return out

    @staticmethod
    def _bevel_profile(profile):
        kinds = {1: "AUTO", 2: "VECTOR", 3: "ALIGN", 5: "FREE", 0: "FREE"}
        return [(safe_get(p, "x"), safe_get(p, "y"),
                 kinds.get(int_val(safe_get(p, "h1")), "AUTO"),
                 kinds.get(int_val(safe_get(p, "h2")), "AUTO"))
                for p in as_list(safe_get(profile, "path"))]

    def extract_nodetree(self, tree):
        result = {"nodes": [], "links": [],
                  "idname": cstr(safe_get(tree, "idname")),
                  "anim": self._extract_anim(tree)}
        if tree is None:
            return result
        _NODE_TYPE_RENAMES = {
            "ShaderNodeOutput": "ShaderNodeOutputMaterial",
            "ShaderNodeGeometry": "ShaderNodeNewGeometry",
            "ShaderNodeToon": "ShaderNodeBsdfToon",
            "ShaderNodeTexMusgrave": "ShaderNodeTexNoise",
            "ShaderNodeBsdfSubsurface": "ShaderNodeSubsurfaceScattering",
        }
        _NODE_INPUT_RENAMES = {
            "ShaderNodeTexMusgrave": {"Lacunarity": "Roughness"},
            "ShaderNodeBsdfSubsurface": {"Subsurface": "Scale",
                                         "Subsurface Radius": "Radius"},
        }
        for node in listbase_items(safe_get(tree, "nodes")):
            ninfo = {
                "name": cstr(safe_get(node, "name")),
                "idname": cstr(safe_get(node, "idname")),
                # "locx" and "locy" before Blender 4.3
                "location": _stored_value(node, "location|locx+locy")
                or (0, 0),
                "inputs": [],
                "outputs": [],
                "group": None, "group_id": None,
                "parent": cstr(safe_get(safe_get(node, "parent"), "name")),
            }
            key = "NODE/" + ninfo["idname"]
            compositor = ninfo["idname"].startswith("CompositorNode")
            if self.version < 500 and key + "@4" in FIELD_MAPS:
                key += "@4"
            elif ninfo["idname"] == "CompositorNodeComposite" and \
                    self.version >= 500:
                ninfo["skip"] = True  # only there for older versions
            ninfo["fields"] = read_mapped(key, node)
            if ninfo["idname"] not in KNOWN_NODE_TYPES:
                self.warn(f"Node '{ninfo['name']}' ({ninfo['idname']}): "
                          "settings of this node type are not known, only "
                          "its input values are exported.")
            # Inputs with default values
            for sock in listbase_items(safe_get(node, "inputs")):
                dv = self._socket_default(sock)
                ninfo["inputs"].append({
                    "name": cstr(safe_get(sock, "name")),
                    "identifier": cstr(safe_get(sock, "identifier")),
                    "type": int_val(safe_get(sock, "type")),
                    "default": dv,
                    "menu": int_val(safe_get(safe_get(
                        sock, "default_value"), "value"), None)
                    if int_val(safe_get(sock, "type")) == 15 else None,
                })
            for sock in listbase_items(safe_get(node, "outputs")):
                dv = None
                if ninfo["idname"] in VALUE_IN_OUTPUT_NODES:
                    dv = self._socket_default(sock)
                ninfo["outputs"].append({
                    "name": cstr(safe_get(sock, "name")),
                    "identifier": cstr(safe_get(sock, "identifier")),
                    "default": dv,
                })
            ref = data_ref(safe_get(node, "id"))
            if ref is not None and ref.cls in ("NodeTree", "bNodeTree"):
                ninfo["group"] = ref.name
            storage = safe_get(node, "storage")
            if type(storage).__name__ == "ColorBand":
                ninfo["ramp"] = self._extract_colorband(storage)
            elif type(storage).__name__ == "CurveMapping":
                ninfo["curves"] = self._extract_curve_mapping(storage)
                ninfo["curve_props"] = self._curve_mapping_props(storage)
            elif safe_get(storage, "mapping") is not None:
                mapping = safe_get(storage, "mapping")
                ninfo["curves"] = self._extract_curve_mapping(mapping)
                ninfo["curve_props"] = self._curve_mapping_props(mapping)
            ninfo["id"] = int_val(safe_get(node, "identifier"), None)
            if safe_get(storage, "output_node_id") is not None:
                ninfo["pair"] = int_val(safe_get(storage, "output_node_id"))
            self._extract_node_items(ninfo, storage)
            if compositor:
                self._extract_compositor_node(ninfo, node, storage)
            _orig_idn = ninfo["idname"]
            if _orig_idn in ("ShaderNodeMaterial", "ShaderNodeInputMaterial"):
                ninfo["skip"] = True
            elif _orig_idn in _NODE_TYPE_RENAMES:
                ninfo["idname"] = _NODE_TYPE_RENAMES[_orig_idn]
                _iren = _NODE_INPUT_RENAMES.get(_orig_idn) or {}
                if _iren:
                    for _inp in ninfo["inputs"]:
                        if _inp["name"] in _iren:
                            _inp["renamed"] = _iren[_inp["name"]]
            result["nodes"].append(ninfo)
        # Links are stored by socket position: names are not unique (Mix
        # Shader has two "Shader" inputs, Math several "Value").
        by_name = {n["name"]: n for n in result["nodes"]}
        for link in listbase_items(safe_get(tree, "links")):
            fn, tn = safe_get(link, "fromnode"), safe_get(link, "tonode")
            fs, ts = safe_get(link, "fromsock"), safe_get(link, "tosock")
            src = by_name.get(cstr(safe_get(fn, "name")))
            dst = by_name.get(cstr(safe_get(tn, "name")))
            if src is None or dst is None:
                continue
            fi = self._socket_index(src["outputs"], fs)
            ti = self._socket_index(dst["inputs"], ts)
            if fi is None or ti is None:
                self.warn(f"Link {src['name']} -> {dst['name']} could not "
                          "be read.")
                continue
            result["links"].append((src["name"], fi, dst["name"], ti))
        # Interface-Sockets (Group Input/Output, v.a. Geometry Nodes)
        _iface, _panels = [], []
        try:
            _ti = safe_get(tree, "tree_interface")
            if _ti is not None:
                def _walk_panel(_panel, _depth=0, _parent=None):
                    if _panel is None or _depth > 8:
                        return
                    _arrp = ptr_of(_panel, "items_array")
                    _num = int_val(safe_get(_panel, "items_num"), 0)
                    _items = []
                    if _arrp and _num:
                        for _a in self.reader.decode_ptr_array(_arrp, _num):
                            _o = self.reader.obj_from_addr(_a)
                            if _o is not None:
                                _items.append(_o)
                    else:
                        _items = listbase_items(safe_get(_panel, "items"))
                    for _it in _items:
                        _st = safe_get(_it, "socket_type")
                        if _st is not None:
                            _iface.append({
                                "name": cstr(safe_get(_it, "name")),
                                "identifier": cstr(safe_get(_it, "identifier")),
                                "default": self._interface_default(_it, cstr(_st)),
                                "socket_type": cstr(_st),
                                "flag": int_val(safe_get(_it, "flag"), 1),
                                "props": self._interface_props(_it, cstr(_st)),
                                "panel": _parent,
                                "menu": int_val(safe_get(safe_get(
                                    _it, "socket_data"), "value"), None)
                                if cstr(_st) == "NodeSocketMenu" else None,
                            })
                        else:
                            _panels.append({
                                "name": cstr(safe_get(_it, "name")),
                                "description": cstr(safe_get(_it, "description")),
                                "closed": bool(int_val(safe_get(_it, "flag")) & 1),
                                "parent": _parent, "before": len(_iface)})
                            _walk_panel(_it, _depth + 1, len(_panels) - 1)
                _walk_panel(safe_get(_ti, "root_panel"))
        except Exception as e:
            self.warn("The inputs and outputs of a node group could not be "
                      f"read: {e}")
        result["interface"] = _iface
        result["panels"] = _panels
        return result

    @staticmethod
    def _socket_index(infos, sock):
        ident = cstr(safe_get(sock, "identifier"))
        name = cstr(safe_get(sock, "name"))
        for i, inf in enumerate(infos):
            if inf["identifier"] == ident and ident:
                return i
        for i, inf in enumerate(infos):
            if inf["name"] == name:
                return i
        return None

    def _extract_compositor_node(self, ninfo, node, storage):
        idname = ninfo["idname"]
        if idname == "CompositorNodeRLayers":
            ninfo["view_layer"] = int_val(safe_get(node, "custom1"))
        elif idname == "CompositorNodeCryptomatteV2":
            names = [cstr(safe_get(e, "name")) for e in listbase_items(
                safe_get(storage, "entries"))]
            if any(names):
                ninfo["fields"].append(("matte_id", ",".join(names)))
        elif idname == "CompositorNodeOutputFile" and "items" not in ninfo:
            # before 5.0: one input per file
            slots = [safe_get(sock, "storage") for sock in listbase_items(
                safe_get(node, "inputs"))]
            ninfo["file_slots"] = [
                (cstr(safe_get(slot, "path")), {
                    k: bool(int_val(v)) for k, v in (
                        ("use_node_format", safe_get(slot, "use_node_format")),
                        ("save_as_render", safe_get(slot, "save_as_render")))
                    if v is not None}, cstr(safe_get(slot, "layer")))
                for slot in slots if slot is not None]

    def _compositor(self, scene):
        """The compositor of a scene: a node group since Blender 5.0, before
        that a tree of its own."""
        group = data_ref(safe_get(scene, "compositing_node_group"))
        if group is not None:
            return {"group": group.name}
        tree = safe_get(scene, "nodetree")
        if tree is None:
            return None
        tree = self.extract_nodetree(tree)
        return {"tree": tree, "use": bool(int_val(safe_get(
            scene, "use_nodes")))} if tree["nodes"] else None

    @staticmethod
    def _extract_node_items(ninfo, storage):
        """Item lists that define the sockets of a node."""
        for rna, path, count, first, more in NODE_ITEMS.get(ninfo["idname"], ()):
            total = _stored_value(storage, count)
            if total is None:  # file from before the list existed
                continue
            rows, ids = [], []
            for item in as_list(_stored_value(storage, path))[:int_val(total)]:
                name = cstr(safe_get(item, "name"))
                args = (name,) if first else ()
                if first == "socket_type" or ninfo["idname"] == \
                        "GeometryNodeFieldToGrid":
                    args = (SOCKET_TYPES.get(
                        int_val(safe_get(item, first)), "FLOAT"), name)
                elif first == "data_type":
                    args = (ATTRIBUTE_SOCKETS.get(
                        int_val(safe_get(item, first)), "FLOAT"), name)
                props = []
                for attr, field, kind in more:
                    v = safe_get(item, field)
                    if v is None:
                        continue
                    if kind is None:
                        v = cstr(v)
                    elif kind == "bool":
                        props.append((attr, bool(int_val(v))))
                        continue
                    elif isinstance(kind, int):
                        v = bool(int_val(v) & kind)
                    else:
                        v = kind.get(int_val(v)) if int_val(v) else None
                    if v:
                        props.append((attr, v))
                rows.append((args, props))
                ids.append(int_val(safe_get(item, "identifier")))
            ninfo.setdefault("items", []).append((rna, rows, ids))

    @staticmethod
    def _interface_props(item, socket_type):
        """Settings of a node group socket that differ from the defaults."""
        props = []
        data = safe_get(item, "socket_data")
        flag = int_val(safe_get(item, "flag"))
        subtype = SOCKET_SUBTYPES.get(int_val(safe_get(data, "subtype")))
        if subtype:
            props.append(("subtype", subtype))
        dim = int_val(safe_get(data, "dimensions"), 3)
        if socket_type.startswith("NodeSocketVector") and dim in (2, 4):
            props.append(("dimensions", dim))
        low, high = safe_get(data, "min"), safe_get(data, "max")
        for attr, v, unlimited in (("min_value", low, isinstance(low, float) and low < -3e38 or low == -2147483648),
                                   ("max_value", high, isinstance(high, float) and high > 3e38 or high == 2147483647)):
            if v is not None and not unlimited and \
                    socket_type.startswith(("NodeSocketFloat", "NodeSocketInt",
                                            "NodeSocketVector")):
                props.append((attr, v))
        description = cstr(safe_get(item, "description"))
        if description:
            props.append(("description", description))
        structure = STRUCTURE_TYPES.get(int_val(safe_get(item, "structure_type")))
        if structure not in (None, "AUTO", "SINGLE"):  # SINGLE: also a flag
            props.append(("structure_type", structure))
        for attr, bit in INTERFACE_FLAGS:
            if flag & bit:
                props.append((attr, True))
        domain = int_val(safe_get(item, "attribute_domain"))
        if domain in DOMAINS and domain:
            props.append(("attribute_domain", DOMAINS[domain]))
        attribute = cstr(safe_get(item, "default_attribute_name"))
        if attribute:
            props.append(("default_attribute_name", attribute))
        default = INTERFACE_DEFAULTS.get(int_val(safe_get(item, "default_input")))
        if default:
            props.append(("default_input", default))
        return props

    def _menu_entry(self, tree, node, index, value, depth=0):
        """Name and position of a menu entry: a menu socket stores only a
        number, the entries come from a Menu Switch node further down."""
        if value is None or depth > 20 or not node:
            return None
        follow = None
        if node.get("items") and node["idname"] == "GeometryNodeMenuSwitch":
            if index == 0:
                _rna, rows, ids = node["items"][0]
                if value in ids:
                    at = ids.index(value)
                    return rows[at][0][0], at
        elif index < len(node["inputs"]) and value in MENU_INPUTS.get(
                node["idname"], {}).get(node["inputs"][index]["identifier"], ()):
            return MENU_INPUTS[node["idname"]][
                node["inputs"][index]["identifier"]][value], value
        elif node.get("group"):
            follow = self.node_groups.get(node["group"])
            if index < len(node["inputs"]):
                return self._menu_of_group(
                    follow, node["inputs"][index]["identifier"], value, depth + 1)
        elif node["idname"] in ("NodeReroute", "GeometryNodeSwitch"):
            return self._menu_follow(tree, node["name"], 0, value, depth + 1)
        return None

    def _menu_follow(self, tree, name, output, value, depth):
        nodes = {n["name"]: n for n in tree["nodes"]}
        for fn, fi, tn, ti in tree["links"]:
            if fn == name and fi == output:
                found = self._menu_entry(tree, nodes.get(tn), ti, value, depth)
                if found:
                    return found
        return None

    def _menu_of_group(self, tree, identifier, value, depth=0):
        for node in tree["nodes"] if tree and value is not None else ():
            if node["idname"] == "NodeGroupInput":
                for i, sock in enumerate(node["outputs"]):
                    if sock["identifier"] == identifier:
                        found = self._menu_follow(tree, node["name"], i,
                                                  value, depth)
                        if found:
                            return found
        return None

    def _interface_default(self, item, socket_type):
        """Default value of a node group input, None if it has none."""
        data = safe_get(item, "socket_data")
        v = safe_get(data, "value")
        if socket_type.startswith(("NodeSocketObject", "NodeSocketCollection",
                                   "NodeSocketMaterial", "NodeSocketImage",
                                   "NodeSocketTexture", "NodeSocketMenu")):
            return None
        if socket_type.startswith("NodeSocketBool"):
            return bool(int_val(v))
        if socket_type.startswith("NodeSocketString"):
            return cstr(v) if isinstance(v, (bytes, bytearray)) else None
        if isinstance(v, tuple):
            dim = int_val(safe_get(data, "dimensions"), 3)
            return tuple(v[:dim]) if socket_type.startswith(
                "NodeSocketVector") else tuple(v)
        return v if isinstance(v, (int, float)) else None

    def _extract_colorband(self, band):
        tot = int_val(safe_get(band, "tot"))
        stops = []
        for el in as_list(safe_get(band, "data"))[:tot]:
            stops.append((float(safe_get(el, "pos") or 0.0),
                          tuple(float(safe_get(el, c) or 0.0) for c in "rgba")))
        return {
            "stops": stops,
            "color_mode": {0: "RGB", 1: "HSV", 2: "HSL"}.get(
                int_val(safe_get(band, "color_mode")), "RGB"),
            "interpolation": {0: "LINEAR", 1: "EASE", 2: "B_SPLINE",
                              3: "CARDINAL", 4: "CONSTANT"}.get(
                int_val(safe_get(band, "ipotype")), "LINEAR"),
            "hue_interpolation": {0: "NEAR", 1: "FAR", 2: "CW", 3: "CCW"}.get(
                int_val(safe_get(band, "ipotype_hue")), "NEAR"),
        }

    def extract_material(self, mat):
        name = obj_name(mat) or "Material"
        if name in self.materials:
            return self.materials[name]
        diffuse = safe_get(mat, "diffuse_color")
        info = {
            "name": name,
            "diffuse_color": tuple(diffuse) if isinstance(diffuse, tuple)
            else _stored_value(mat, "r+g+b+a|r+g+b+alpha"),
            "use_nodes": bool(int_val(safe_get(mat, "use_nodes"), 0)) if safe_get(mat, "use_nodes") is not None else None,
            "nodetree": {"nodes": [], "links": []},
            "idprops": self.extract_idprops(safe_get(mat, "id")),
            "fields": read_mapped("MATERIAL", mat),
            "fake_user": has_fake_user(mat),
            "anim": self._extract_anim(mat),
        }
        if self.options.get("include_nodes", True):
            info["nodetree"] = self.extract_nodetree(safe_get(mat, "nodetree"))
        self.materials[name] = info
        return info

    # -- Simple data-blocks ---------------------------------------------------
    def extract_lamp(self, lamp):
        name = obj_name(lamp) or "Lamp"
        if name in self.lamps:
            return self.lamps[name]
        _col = safe_get(lamp, "color")
        if isinstance(_col, tuple) and len(_col) >= 3:
            _rgb = tuple(_col[:3])
        elif (safe_get(lamp, "r") is not None and safe_get(lamp, "g") is not None
                and safe_get(lamp, "b") is not None):
            _rgb = (safe_get(lamp, "r"), safe_get(lamp, "g"), safe_get(lamp, "b"))
        else:
            _rgb = None
        info = {
            "name": name,
            "type_int": int_val(safe_get(lamp, "type")),
            "color": _rgb,
            "fields": [],
            "nodetree": self.extract_nodetree(safe_get(lamp, "nodetree")),
            "anim": self._extract_anim(lamp), "fake_user": has_fake_user(lamp),
            "idprops": self.extract_idprops(safe_get(lamp, "id")),
        }
        info["fields"] = read_mapped(
            "LIGHT/" + LAMP_TYPE_MAP.get(info["type_int"], "POINT"), lamp)
        self.lamps[name] = info
        return info

    def extract_camera(self, cam):
        name = obj_name(cam) or "Camera"
        if name in self.cameras:
            return self.cameras[name]
        info = {
            "name": name,
            "props": simple_props(cam, skip=("id", "adt", "dof", "pano")),
            "fields": read_mapped("CAMERA", cam),
            "anim": self._extract_anim(cam), "fake_user": has_fake_user(cam),
            "idprops": self.extract_idprops(safe_get(cam, "id")),
        }
        _cp = info["props"]
        if "clipsta" in _cp and "clip_start" not in _cp:
            _cp["clip_start"] = _cp.pop("clipsta")
        if "clipend" in _cp and "clip_end" not in _cp:
            _cp["clip_end"] = _cp.pop("clipend")
        self.cameras[name] = info
        return info

    @staticmethod
    def _bone_color(bone):
        """The colors of a bone with the palette "CUSTOM"."""
        if _stored_value(bone, "color.palette_index") != -1:
            return []
        custom = safe_get(safe_get(bone, "color"), "custom")
        return [("color.custom." + prop, tuple(
            c / 255 for c in bytes(safe_get(custom, field) or b"\0\0\0")[:3]))
            for prop, field in (("normal", "solid"), ("select", "select"),
                                ("active", "active"))]

    def _bone_collections(self, arm):
        """[(name, index of the parent, visible, solo, bones, properties)],
        since Blender 4.0."""
        items = listbase_items(safe_get(arm, "collections"))
        parent = {}
        for i, coll in enumerate(items):
            first = int_val(safe_get(coll, "child_index"))
            for c in range(first, first + int_val(
                    safe_get(coll, "child_count"))):
                parent[c] = i
        out = []
        for i, coll in enumerate(items):
            flags = int_val(safe_get(coll, "flags"))
            out.append((
                cstr(safe_get(coll, "name")), parent.get(i),
                bool(flags & 1), bool(flags & 16),
                [cstr(safe_get(safe_get(m, "bone"), "name"))
                 for m in listbase_items(safe_get(coll, "bones"))],
                self._idprop_group(type("_Props", (), {
                    "properties": safe_get(coll, "prop")}))))
        return out

    def extract_armature(self, arm):
        name = obj_name(arm) or "Armature"
        if name in self.armatures:
            return self.armatures[name]
        bones = []

        def _collect_bones(first):
            # bonebase holds only top-level bones; children are in childbase
            for bone in listbase_items(first):
                parent_name = None
                if ptr_of(bone, "parent"):
                    pobj = self.reader.obj_from_addr(ptr_of(bone, "parent"))
                    if pobj is not None:
                        parent_name = cstr(safe_get(pobj, "name"))
                bones.append({
                    "name": cstr(safe_get(bone, "name")),
                    "parent": parent_name,
                    "head": tuple(safe_get(bone, "arm_head") or (0, 0, 0)),
                    "tail": tuple(safe_get(bone, "arm_tail") or (0, 0, 0)),
                    "roll": safe_get(bone, "arm_roll") or 0.0,
                    # files before Blender 2.5 store no roll
                    "z_axis": None if safe_get(bone, "arm_roll") is not None
                    else _stored_value(
                        bone, "arm_mat.8+arm_mat.9+arm_mat.10"),
                    "flag": int_val(safe_get(bone, "flag")),
                    "matrix": safe_get(bone, "arm_mat"),
                    "fields": read_mapped("BONE", bone)
                    + self._bone_color(bone) + [
                        (prop, bone_name) for prop, bone_name in (
                            (f"bbone_custom_handle_{end}",
                             cstr(safe_get(safe_get(bone, field), "name") or b""))
                            for end, field in (("start", "bbone_prev"),
                                               ("end", "bbone_next")))
                        if bone_name],
                    "idprops": self._idprop_group(type("_Props", (), {
                        "properties": safe_get(bone, "prop")})),
                })
                _collect_bones(safe_get(bone, "childbase"))

        _collect_bones(safe_get(arm, "bonebase"))
        info = {"name": name, "bones": bones,
                "fields": read_mapped("ARMATURE", arm),
                "anim": self._extract_anim(arm), "fake_user": has_fake_user(arm),
                "collections": self._bone_collections(arm),
                "idprops": self.extract_idprops(safe_get(arm, "id"))}
        self.armatures[name] = info
        return info

    def extract_text(self, txt):
        name = obj_name(txt) or "Text"
        if name in self.texts:
            return self.texts[name]
        lines = []
        for tl in listbase_items(safe_get(txt, "lines")):
            raw = safe_get(tl, "line")
            if isinstance(raw, (bytes, bytearray)):
                lines.append(cstr(bytes(raw)))
            else:
                ptr = ptr_of(tl, "line")
                blk, bdata = self.reader.block_bytes(ptr)
                lines.append(cstr(bdata) if bdata else "")
        info = {"name": name, "content": "\n".join(lines)}
        self.texts[name] = info
        return info

    def _packed_data(self, block):
        """Content of the file packed into a data-block, or None."""
        ptr = ptr_of(block, "packedfile")
        if not ptr:
            items = listbase_items(safe_get(block, "packedfiles"), 1)
            ptr = ptr_of(items[0], "packedfile") if items else 0
        packed = self.reader.obj_from_addr(ptr) if ptr else None
        size, ptr = int_val(safe_get(packed, "size")), ptr_of(packed, "data")
        if size <= 0 or not ptr:
            return None
        _b, data = self.reader.block_bytes(ptr)
        return bytes(data[:size]) if data and len(data) >= size else None

    def extract_files(self):
        """Fonts and sounds: name -> path and packed content."""
        for struct_name, found in (("VFont", self.fonts),
                                   ("bSound", self.sounds)):
            for block in self.list_struct(struct_name):
                path = cstr(_stored_value(block, "filepath|name") or b"")
                if path == "<builtin>":
                    continue
                found[obj_name(block)] = {"path": path,
                                          "packed": self._packed_data(block)}

    def extract_texture(self, tex):
        kind = TEXTURE_TYPE_MAP.get(int_val(safe_get(tex, "type")), "NONE")
        ramp = safe_get(tex, "coba")
        self.textures[obj_name(tex)] = {
            "type": kind, "fields": read_mapped("TEXTURE/" + kind, tex),
            "ramp": self._extract_colorband(ramp) if ramp is not None and
            int_val(safe_get(tex, "flag")) & 1 else None,
            "fake_user": has_fake_user(tex), "anim": self._extract_anim(tex),
            "idprops": self.extract_idprops(safe_get(tex, "id"))}

    def extract_particles(self, part):
        name = obj_name(part)
        self.particles[name] = {
            "fields": read_mapped("PARTICLES", part),
            "curves": self._curve_maps("PARTICLES", part),
            "fake_user": has_fake_user(part), "anim": self._extract_anim(part),
            "idprops": self.extract_idprops(safe_get(part, "id"))}
        if any(as_list(safe_get(part, "mtex"))) or ptr_of(part, "mtex"):
            self.warn(f"Particle settings '{name}': the texture slots are "
                      "not exported.")

    def extract_image(self, img):
        name = obj_name(img) or "Image"
        if name in self.images:
            return self.images[name]
        size = safe_get(img, "size")
        # settings of generated images: per tile since Blender 3.1
        tiles = listbase_items(safe_get(img, "tiles"), 1)
        made = tiles[0] if tiles and isinstance(
            safe_get(tiles[0], "gen_x"), int) else img
        gx, gy = safe_get(made, "gen_x"), safe_get(made, "gen_y")
        if isinstance(gx, int) and gx and isinstance(gy, int) and gy:
            imgsize = (gx, int_val(gy))
        elif isinstance(size, tuple) and len(size) >= 2 and size[0]:
            imgsize = tuple(size[:2])
        else:
            imgsize = None
        info = {
            "name": name,
            # stored as "name" in the file
            "filepath": cstr(_stored_value(img, "filepath|name") or b""),
            "size": imgsize,
            "source": int_val(safe_get(img, "source")),
            "type": int_val(safe_get(img, "type")),
            "colorspace": cstr(_stored_value(
                img, "colorspace_settings.name") or b"") or None,
            "generated": (
                {1: "UV_GRID", 2: "COLOR_GRID"}.get(
                    int_val(safe_get(made, "gen_type")), "BLANK"),
                tuple(safe_get(made, "gen_color") or (0.0, 0.0, 0.0, 1.0))),
            "alpha_mode": {1: "PREMUL", 2: "CHANNEL_PACKED", 3: "NONE"}.get(
                int_val(safe_get(img, "alpha_mode"))),
        }
        try:
            data = self._packed_data(img)
            if data:
                info["packed"] = data
                if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
                    info["size"] = struct.unpack(">II", data[16:24])
        except Exception as e:
            self.warn(f"Image '{name}': the packed file could not be read: {e}")
        self.images[name] = info
        return info

    def extract_simple_data(self, data_obj, category):
        """Lattice, MetaBall, PointCloud, Volume, Speaker, LightProbe, hair
        curves and unknown data."""
        name = obj_name(data_obj) or category
        key = (category, name)
        if key in self.simple_data:
            return self.simple_data[key]
        info = {"category": category, "name": name,
                "props": simple_props(data_obj, skip=("id", "adt")),
                "fields": read_mapped(category, data_obj)
                if category in FIELD_MAPS else [],
                "fake_user": has_fake_user(data_obj),
                "anim": self._extract_anim(data_obj),
                "idprops": self.extract_idprops(safe_get(data_obj, "id")),
                "materials": [
                    self.reader.name_from_ptr(p)
                    for p in self.reader.decode_ptr_array(
                        ptr_of(data_obj, "mat"),
                        int_val(safe_get(data_obj, "totcol")))]}
        if category == "LATTICE":
            size = [int_val(safe_get(data_obj, f), 1)
                    for f in ("pntsu", "pntsv", "pntsw")]
            info["size"] = size
            info["points"] = [
                tuple(safe_get(p, "vec") or (0, 0, 0))[:3]
                for p in as_list(safe_get(data_obj, "def_")
                                 or safe_get(data_obj, "def"))]
            info["keys"] = self._extract_curve_keys(data_obj, [3])
            groups = self._extract_vertex_groups(data_obj, len(info["points"]))
            info["vertex_groups"], info["vgroup_weights"] = groups
        elif category == "META":
            info["fields"] = [f for f in info["fields"] if f[0]
                              != "use_auto_texspace"] + texture_space(data_obj)
            info["elements"] = [
                [("co", tuple(safe_get(el, f) or 0.0 for f in "xyz"))]
                + read_mapped("METAELEMENT", el)
                for el in listbase_items(safe_get(data_obj, "elems"))]
        elif category == "LIGHT_PROBE":
            info["type"] = PROBE_TYPE_MAP.get(
                int_val(safe_get(data_obj, "type")), "SPHERE")
            info["fields"] = read_mapped("PROBE/" + info["type"], data_obj)
            group = safe_get(data_obj, "visibility_grp")
            if group is not None:
                info["fields"].append(("visibility_collection",
                                       DataRef("Collection", obj_name(group))))
        elif category == "VOLUME":
            info["fields"].append((
                "filepath", cstr(_stored_value(data_obj, "filepath") or b"")))
            if safe_get(data_obj, "packedfile") is not None:
                self.warn(f"Volume '{name}': the packed file is not exported.")
        elif category == "SPEAKER":
            sound = safe_get(data_obj, "sound")
            if sound is not None:
                info["fields"].append(
                    ("sound", DataRef("bSound", obj_name(sound))))
        elif category == "POINTCLOUD":
            total = int_val(safe_get(data_obj, "totpoint"))
            info["positions"], info["attributes"] = self._cloud_attributes(
                data_obj, "pdata", total, "POINT")
        elif category == "CURVES":
            geo = safe_get(data_obj, "geometry")
            count = int_val(safe_get(geo, "curve_size"))
            points = int_val(safe_get(geo, "point_size"))
            _b, raw = self.reader.block_bytes(ptr_of(geo, "curve_offsets"))
            offsets = struct.unpack(
                self.reader.endian + "%di" % (count + 1),
                raw[:4 * (count + 1)]) if raw else (0,)
            info["sizes"] = [b - a for a, b in zip(offsets, offsets[1:])]
            proxy = type("_Geometry", (), {
                "id": safe_get(data_obj, "id"),
                "_blk_off": getattr(data_obj, "_blk_off", None),
                "totpoint": points, "curve_size": count,
                "attribute_storage": safe_get(geo, "attribute_storage"),
                "point_data": safe_get(geo, "point_data"),
                "curve_data": safe_get(geo, "curve_data")})()
            info["positions"], attrs = self._cloud_attributes(
                proxy, "point_data", points, "POINT")
            info["attributes"] = attrs + self._cloud_attributes(
                proxy, "curve_data", count, "CURVE")[1]
            surface = safe_get(data_obj, "surface")
            if surface is not None:
                info["fields"] = [
                    ("surface", DataRef("Object", obj_name(surface))),
                    ("surface_uv_map", cstr(_stored_value(
                        data_obj, "surface_uv_map") or b""))]
        self.simple_data[key] = info
        return info

    def _cloud_attributes(self, block, field, count, domain):
        """(positions, [(domain, name, type, values)]) of points or curves."""
        positions = []
        for lay in self._cd_layers(block, field):
            if cstr(safe_get(lay, "name")) == "position" and domain == "POINT":
                positions = self._decode_float_layer(
                    self._layer_data_ptr(lay), count) or []
        return positions, [
            (domain,) + a for a in self._plain_attributes(block, field, count)]

    def _extract_curve_keys(self, block, layout):
        """Shape keys of curves and lattices. `layout`: numbers per point
        (12 = Bezier point, 6 = other curve point, 3 = lattice point; a single
        entry stands for all). None without keys."""
        key = self.reader.obj_from_addr(ptr_of(block, "key"))
        blocks = listbase_items(safe_get(key, "block"))
        if not blocks:
            return None
        names = [cstr(safe_get(b, "name")) or "Key" for b in blocks]
        out = []
        for blk in blocks:
            _b, raw = self.reader.block_bytes(ptr_of(blk, "data"))
            vals = struct.unpack(self.reader.endian + "%df" % (
                len(raw or b"") // 4), (raw or b"")[:len(raw or b"") // 4 * 4])
            sizes = layout * (len(vals) // 3) if layout == [3] else layout
            points, at = [], 0
            for n in sizes:
                v = vals[at:at + n]
                at += n
                if len(v) == n:
                    points.append({12: v[:11], 6: v[:5]}.get(n, v))
            rel = int_val(safe_get(blk, "relative"))
            props = [("slider_min", safe_get(blk, "slidermin")),
                     ("slider_max", safe_get(blk, "slidermax")),
                     ("value", safe_get(blk, "curval")),
                     ("mute", bool(int_val(safe_get(blk, "flag")) & 1)),
                     ("vertex_group", cstr(safe_get(blk, "vgroup")))]
            out.append((cstr(safe_get(blk, "name")) or "Key",
                        [(k, v) for k, v in props if v not in (None, "", False)],
                        names[rel] if 0 < rel < len(names) else None, points))
        return {"keys": out, "anim": self._extract_anim(key),
                "relative": bool(int_val(safe_get(key, "type"), 1)),
                "eval_time": safe_get(key, "ctime")}

    # -- Animation / drivers --------------------------------------------------
    def _extract_fmodifiers(self, fc):
        """[(type, fields, extra)] of an F-Curve or NLA strip. extra: the
        coefficients of a Generator, the points of an Envelope."""
        out = []
        for mod in listbase_items(safe_get(fc, "modifiers")):
            kind = FMODIFIER_TYPE_MAP.get(int_val(safe_get(mod, "type")))
            if kind is None:
                self.warn("An F-Curve modifier of an unknown type is not "
                          "exported.")
                continue
            data, extra = safe_get(mod, "data"), None
            if kind == "GENERATOR":
                _b, raw = self.reader.block_bytes(ptr_of(data, "coefficients"))
                n = min(int_val(safe_get(data, "arraysize")),
                        len(raw or b"") // 4)
                extra = struct.unpack(self.reader.endian + "%df" % n,
                                      (raw or b"")[:4 * n])
            elif kind == "ENVELOPE":
                extra = [tuple(safe_get(p, f) for f in ("time", "min", "max"))
                         for p in as_list(safe_get(data, "data"))]
            out.append((kind, read_mapped("FMOD/" + kind, mod), extra))
        return out

    def _extract_nla(self, adt):
        """NLA tracks with their strips."""
        tracks = []
        for track in listbase_items(safe_get(adt, "nla_tracks")):
            strips = []
            for strip in listbase_items(safe_get(track, "strips")):
                action = safe_get(strip, "act")
                name = cstr(safe_get(strip, "name"))
                if action is None:
                    self.warn(f"NLA strip '{name}': only strips with an "
                              "action are exported (no sounds, transitions "
                              "or groups).")
                    continue
                fields = [("action_frame_start", safe_get(strip, "actstart")),
                          ("action_frame_end", safe_get(strip, "actend")),
                          ("scale", safe_get(strip, "scale")),
                          ("repeat", safe_get(strip, "repeat")),
                          ("frame_end_ui", safe_get(strip, "end"))]
                fields += [f for f in read_mapped("STRIP", strip)
                           if not f[0].endswith("_raw")]
                if any(k == "use_animated_influence" and v for k, v in fields):
                    fields.append(("influence", safe_get(strip, "influence")))
                if listbase_items(safe_get(strip, "fcurves")):
                    self.warn(f"NLA strip '{name}': its own animation "
                              "(influence, time) is not exported.")
                strips.append({
                    "name": name, "action": obj_name(action),
                    "slot": int_val(safe_get(strip, "action_slot_handle")),
                    "start": safe_get(strip, "start") or 0.0,
                    "fields": [f for f in fields if f[1] is not None],
                    "modifiers": self._extract_fmodifiers(strip)})
            flag = int_val(safe_get(track, "flag"))
            tracks.append({
                "name": cstr(safe_get(track, "name")), "strips": strips,
                "fields": [(k, True) for k, bit in (
                    ("mute", 4), ("is_solo", 8), ("lock", 16)) if flag & bit]})
        return tracks

    def extract_fcurve(self, fc):
        keys = []
        bt = safe_get(fc, "bezt")
        if bt is not None:
            for k in as_list(bt):
                vec = safe_get(k, "vec") or ()
                if len(vec) >= 9:
                    keys.append({
                        "frame": vec[3], "value": vec[4],
                        "hl": tuple(vec[0:3]), "hr": tuple(vec[6:9]),
                        "h1": int_val(safe_get(k, "h1")),
                        "h2": int_val(safe_get(k, "h2")),
                        "ipo": int_val(safe_get(k, "ipo")),
                        "easing": int_val(safe_get(k, "easing")),
                    })
        if not keys:
            fpt = safe_get(fc, "fpt")
            if fpt is not None:
                for k in as_list(fpt):
                    v = safe_get(k, "vec") or ()
                    if len(v) >= 2:
                        keys.append({"frame": v[0], "value": v[1],
                                     "ipo": 1, "hl": None, "hr": None,
                                     "h1": 0, "h2": 0})
        _rp = safe_get(fc, "rna_path")
        if not (isinstance(_rp, (bytes, bytearray)) and _rp):
            _rptr = ptr_of(fc, "rna_path")
            if _rptr:
                _rb, _rraw = self.reader.block_bytes(_rptr)
                if _rraw is not None:
                    _rp = bytes(_rraw)
        return {
            "rna_path": cstr(_rp) if _rp else "",
            "array_index": int_val(safe_get(fc, "array_index")),
            "linear_extend": int_val(safe_get(fc, "extend")) == 1,
            "mute": bool(int_val(safe_get(fc, "flag")) & 16),
            "group": cstr(safe_get(safe_get(fc, "grp"), "name")),
            "modifiers": self._extract_fmodifiers(fc),
            "keys": keys,
        }

    def extract_action(self, act):
        name = obj_name(act) or "Action"
        if name in self.actions:
            return self.actions[name]
        fcurves = []
        # Files with layers keep a copy of the first slot in the old list
        if not int_val(safe_get(act, "layer_array_num")):
            for fc in listbase_items(safe_get(act, "curves")):
                fcurves.append(self.extract_fcurve(fc))
        if not fcurves:
            # Slotted Actions (Blender >= 4.4): layer_array -> strips ->
            # strip_keyframe_data_array -> channelbag_array -> fcurve_array
            try:
                fcurves = self._extract_slotted_fcurves(act)
            except Exception as e:
                self.warn(f"Action '{name}' could not be read: {e}")
        info = {
            "name": name,
            "idroot": int_val(safe_get(act, "idroot")),
            "fcurves": fcurves,
            "slots": {},
            "fields": [("use_fake_user", True)] if has_fake_user(act) else [],
        }
        for addr in self.reader.decode_ptr_array(
                ptr_of(act, "slot_array"),
                int_val(safe_get(act, "slot_array_num"))):
            slot = self.reader.obj_from_addr(addr)
            info["slots"][int_val(safe_get(slot, "handle"))] = (
                _id_type(safe_get(slot, "idtype")),
                cstr(safe_get(slot, "name"))[2:])
        flag = int_val(safe_get(act, "flag"))
        if flag & 4096:
            info["fields"] += [
                ("use_frame_range", True),
                ("frame_start", safe_get(act, "frame_start") or 0.0),
                ("frame_end", safe_get(act, "frame_end") or 0.0)]
        if flag & 8192:
            info["fields"].append(("use_cyclic", True))
        self.actions[name] = info
        return info

    def _extract_slotted_fcurves(self, act):
        out = []
        n_layers = int_val(safe_get(act, "layer_array_num"))
        layer_ptrs = self.reader.decode_ptr_array(
            ptr_of(act, "layer_array"), n_layers)
        skd_ptrs = self.reader.decode_ptr_array(
            ptr_of(act, "strip_keyframe_data_array"),
            int_val(safe_get(act, "strip_keyframe_data_array_num")))
        for lp in layer_ptrs:
            lay = self.reader.obj_from_addr(lp)
            if lay is None:
                continue
            strip_ptrs = self.reader.decode_ptr_array(
                ptr_of(lay, "strip_array"), int_val(safe_get(lay, "strip_array_num")))
            for sp in strip_ptrs:
                strip = self.reader.obj_from_addr(sp)
                if strip is None:
                    continue
                didx = int_val(safe_get(strip, "data_index"))
                if not (0 <= didx < len(skd_ptrs)):
                    continue
                skd = self.reader.obj_from_addr(skd_ptrs[didx])
                if skd is None:
                    continue
                bag_ptrs = self.reader.decode_ptr_array(
                    ptr_of(skd, "channelbag_array"),
                    int_val(safe_get(skd, "channelbag_array_num")))
                for bp in bag_ptrs:
                    bag = self.reader.obj_from_addr(bp)
                    if bag is None:
                        continue
                    slot = int_val(safe_get(bag, "slot_handle"))
                    fc_ptrs = self.reader.decode_ptr_array(
                        ptr_of(bag, "fcurve_array"),
                        int_val(safe_get(bag, "fcurve_array_num")))
                    for fp in fc_ptrs:
                        fc = self.reader.obj_from_addr(fp)
                        if fc is not None:
                            out.append(self.extract_fcurve(fc))
                            out[-1]["slot"] = slot
        return out

    def extract_drivers(self, adt):
        drivers = []
        if adt is None:
            return drivers
        for fc in listbase_items(safe_get(adt, "drivers")):
            drv = safe_get(fc, "driver")
            if drv is None:
                continue
            variables = []
            for var in listbase_items(safe_get(drv, "variables")):
                targets = []
                traw = safe_get(var, "targets")
                tlist = list(traw) if isinstance(traw, tuple) else (
                    [traw] if traw is not None else [])
                for t in tlist:
                    if t is None:
                        continue
                    if not ptr_of(t, "id") and not ptr_of(t, "rna_path") \
                            and not safe_get(t, "data_path"):
                        continue
                    idname = None
                    if ptr_of(t, "id"):
                        idname = self.reader.name_from_ptr(ptr_of(t, "id"))
                    dpath = ""
                    if ptr_of(t, "rna_path"):
                        dpath = cstr(safe_get(t, "rna_path"))
                    if not dpath:
                        _dp = ptr_of(t, "data_path")
                        if _dp:
                            _db, _draw = self.reader.block_bytes(_dp)
                            if _draw is not None:
                                dpath = cstr(bytes(_draw))
                    if not dpath:
                        dpath = cstr(safe_get(t, "data_path"))
                    targets.append({
                        "id_name": idname,
                        "id": data_ref(safe_get(t, "id")),
                        "idtype_int": int_val(safe_get(t, "idtype")),
                        "data_path": dpath,
                        "pchan_name": cstr(safe_get(t, "pchan_name")),
                        "transChan": int_val(safe_get(t, "transChan")),
                        "rotation_mode": int_val(safe_get(t, "rotation_mode")),
                        "flag": int_val(safe_get(t, "flag")),
                    })
                variables.append({
                    "name": cstr(safe_get(var, "name")),
                    "type_int": int_val(safe_get(var, "type")),
                    "targets": targets,
                })
            curve = self.extract_fcurve(fc)
            drivers.append({
                "rna_path": curve["rna_path"], "curve": curve,
                "array_index": int_val(safe_get(fc, "array_index")),
                "type_int": int_val(safe_get(drv, "type"), 1),
                "expression": cstr(safe_get(drv, "expression")),
                "flag": int_val(safe_get(drv, "flag")),
                "variables": variables,
            })
        return drivers

    # -- Modifiers / constraints ----------------------------------------------
    def extract_modifiers(self, obj):
        mods = []
        # Vertex groups: with the data since Blender 3.0, before with the object
        groups = [cstr(safe_get(g, "name")) for g in listbase_items(
            safe_get(safe_get(obj, "data"), "vertex_group_names"))
            or listbase_items(safe_get(obj, "defbase"))]
        cur = safe_get(safe_get(obj, "modifiers"), "first")
        guard = 0
        while cur is not None and guard < 1000:
            guard += 1
            base = safe_get(cur, "modifier") or cur
            mname = cstr(safe_get(base, "name"))
            cls = type(cur).__name__
            props = simple_props(cur, skip=("modifier",))
            # Targets of pointers (Boolean object, mirror object, array object
            # ...)
            refs = {}
            for a in dir(cur):
                if a.startswith("ptr_") or a.startswith("_"):
                    continue
                if a in ("modifier", "file", "tree"):
                    continue
                try:
                    v = getattr(cur, a)
                except Exception:
                    continue
                if v is not None and not isinstance(v, (int, float, bytes, tuple, str)):
                    nm = obj_name(v)
                    if nm:
                        refs[a] = nm
            kind = modifier_bpy_type(cls)
            fields = read_mapped("MOD/" + kind, cur, groups)
            extra = {}
            if kind == "CLOTH":
                extra["rest_key"] = int_val(_stored_value(
                    cur, "sim_parms.shapekey_rest"))
            if kind == "SOFT_BODY":
                fields += [("settings." + k, v)
                           for k, v in read_mapped("SOFTBODY", obj, groups)]
            elif kind == "COLLISION":
                extra["collision"] = read_mapped("COLLISION", obj)
            elif kind == "FLUID":
                part = {1: "DOMAIN", 2: "FLOW", 4: "EFFECTOR"}.get(
                    int_val(safe_get(cur, "type")))
                if part:
                    fields += [("fluid_type", part)] + read_mapped(
                        "FLUID/" + part, cur, groups)
            elif kind == "PARTICLE_SYSTEM":
                system = safe_get(cur, "psys")
                extra["particles"] = {
                    "name": cstr(safe_get(system, "name")),
                    "settings": obj_name(safe_get(system, "part")),
                    "fields": read_mapped("PARTICLESYSTEM", system, groups)}
                if int_val(safe_get(system, "flag")) & 64:
                    self.warn(f"Object '{obj_name(obj)}': the combed hair of "
                              f"'{extra['particles']['name']}' is not "
                              "exported, only its settings.")
            elif kind == "MULTIRES" and int_val(safe_get(cur, "totlvl")):
                self.warn(f"Object '{obj_name(obj)}': the sculpted levels of "
                          f"the Multires modifier '{mname}' are not exported.")
            elif kind == "UV_PROJECT":
                extra["projectors"] = [
                    obj_name(o) for o in as_list(safe_get(cur, "projectors"))[
                        :int_val(safe_get(cur, "num_projectors"))]]
            elif kind in ("HOOK", "GREASE_PENCIL_HOOK"):
                extra["inverse"] = safe_get(cur, "parentinv")
                count = int_val(safe_get(cur, "totindex"))
                data = self.reader.block_bytes(ptr_of(cur, "indexar"))[1] \
                    if count and ptr_of(cur, "indexar") else None
                if data:
                    numbers = array("i", data[:4 * count])
                    if (self.bf.header.endian.value == "<") != (
                            sys.byteorder == "little"):
                        numbers.byteswap()
                    extra["vertices"] = numbers.tolist()
            elif kind in INCOMPLETE_MODIFIERS:
                self.warn(f"Object '{obj_name(obj)}': "
                          f"{INCOMPLETE_MODIFIERS[kind]} of the modifier "
                          f"'{mname}' is not exported.")
            if int_val(safe_get(cur, "profile_type")) == 1:
                extra["profile"] = self._bevel_profile(
                    safe_get(cur, "custom_profile"))
            if ptr_of(cur, BINDINGS.get(kind, ("",))[0]):
                extra["bound"] = True
            extra["curves"] = self._curve_maps("MOD/" + kind, cur)
            inputs = {}
            if cls == "NodesModifierData":
                inputs = self.extract_idprops(safe_get(cur, "settings"))
                if len(inputs) == 1 and isinstance(
                        next(iter(inputs.values())), dict):
                    inputs = next(iter(inputs.values()))
            mods.append({
                "name": mname, "class": cls,
                "bpy_type": kind,
                "type_int": int_val(safe_get(base, "type")),
                "props": props, "refs": refs, "extra": extra,
                "fields": fields + read_mapped("MODBASE", cur),
                "inputs": inputs,
            })
            cur = safe_get(base, "next")
        return mods

    def extract_constraints(self, obj):
        cons = []
        for con in listbase_items(safe_get(obj, "constraints")):
            data_obj = safe_get(con, "data")
            cls = type(data_obj).__name__ if data_obj is not None else "?"
            props = simple_props(data_obj) if data_obj is not None else {}
            refs = {}
            if data_obj is not None:
                for a in dir(data_obj):
                    if a.startswith("ptr_") or a.startswith("_"):
                        continue
                    try:
                        v = getattr(data_obj, a)
                    except Exception:
                        continue
                    if v is not None and not isinstance(v, (int, float, bytes, tuple, str)):
                        nm = obj_name(v)
                        if nm:
                            refs[a] = nm
            bpy_type = DNA_CLASS_TYPES.get(cls, "")
            if bpy_type.startswith("CON/"):
                bpy_type = bpy_type[4:]
            else:
                bpy_type = CONSTRAINT_TYPE_MAP.get(cls)
            inverse = safe_get(data_obj, "invmat")
            cons.append({
                "name": cstr(safe_get(con, "name")),
                "class": cls,
                "bpy_type": bpy_type,
                "props": props, "refs": refs,
                "fields": read_mapped("CON/" + str(bpy_type), con),
                "targets": [
                    [("target", data_ref(safe_get(t, "tar"))),
                     ("subtarget", cstr(safe_get(t, "subtarget"))),
                     ("weight", safe_get(t, "weight"))]
                    for t in listbase_items(safe_get(data_obj, "targets"))
                    if safe_get(t, "tar") is not None]
                if bpy_type == "ARMATURE" else None,
                "inverse_matrix": inverse if isinstance(inverse, tuple)
                and len(inverse) == 16 else None,
            })
        return cons

    # -- Objects --------------------------------------------------------------
    def _mp_budget_ok(self):
        # Parallel extraction is only safe if the vertex budget does not depend
        # on the order: either there are fixed caps per mesh, or the budget
        # cannot be reached at all.
        if getattr(self, "_mesh_caps", None) is not None:
            return True
        _cap = int(self.options.get("max_verts", 100000000) or 100000000)
        if _cap >= 100000000:
            return True
        _tot = 0
        for _m in self.list_struct("Mesh"):
            _tot += int_val(safe_get(_m, "totvert"))
        return _tot <= _cap

    def _extract_objects_parallel(self, objs, jobs):
        # Distribute the objects over several processes. Each one can be read
        # on its own (shared data-blocks are deduplicated by name). The results
        # are merged in the original order, so they are the same as in one
        # process. After any error the caller continues in one process.
        import multiprocessing as _mp
        import tempfile as _tf
        from concurrent.futures import ProcessPoolExecutor as _PPE
        from concurrent.futures import as_completed as _asc
        _tn = self.bf.index.type_names
        _structs = self.bf.index.structures
        _addrs = []
        for _h, _off in self.bf.blocks:
            if _tn[_structs[_h.sdna][0]] == "Object":
                _addrs.append(_h.addr)
        if len(_addrs) != len(objs):
            raise RuntimeError("object block count mismatch")
        _tasks = list(enumerate(_addrs))
        _fd, _path = _tf.mkstemp(suffix=".blend", prefix="blend2code_")
        try:
            with os.fdopen(_fd, "wb") as _fh:
                _fh.write(decompress_blend(self.raw))
            _ctx_name = os.environ.get("BLEND2CODE_MP_CONTEXT", "")
            if _ctx_name in ("spawn", "fork", "forkserver"):
                _ctx = _mp.get_context(_ctx_name)
            else:
                # a process with several threads (web server) must not fork
                _ctx = _mp.get_context(
                    "fork" if os.name == "posix" and sys.platform != "darwin"
                    and threading.active_count() == 1 else "spawn")
            _caps = getattr(self, "_mesh_caps", None)
            _payloads = {}
            with _PPE(max_workers=jobs, mp_context=_ctx,
                      initializer=_mp_worker_init,
                      initargs=(_path, self.filename,
                                dict(self.options), _caps)) as _ex:
                _futs = {_ex.submit(_mp_extract_object, _t): _t[0]
                         for _t in _tasks}
                _done = 0
                for _fut in _asc(_futs):
                    _payloads[_futs[_fut]] = _fut.result()
                    _done += 1
                    self._progress(15 + 35 * _done // max(1, len(_tasks)),
                                   "Reading objects (parallel)")
            for _i in range(len(_tasks)):
                _pl = _payloads[_i]
                for _w in _pl["warnings"]:
                    self.warn(_w)
                if _pl["truncated"]:
                    self._truncated = True
                if _pl["reduced"]:
                    self._reduced = True
                for _k, _v in _pl["meshes"].items():
                    self.meshes.setdefault(_k, _v)
                for _k, _v in _pl["curves"].items():
                    self.curves.setdefault(_k, _v)
                for _k, _v in _pl["gp_data"].items():
                    self.gp_data.setdefault(_k, _v)
                for _k, _v in _pl["armatures"].items():
                    self.armatures.setdefault(_k, _v)
                for _k, _v in _pl["actions"].items():
                    self.actions.setdefault(_k, _v)
                for _k, _v in _pl["simple_data"].items():
                    self.simple_data.setdefault(_k, _v)
                if _pl["info"] is not None:
                    self.objects_info.append(_pl["info"])
                if _pl["error"]:
                    self.warn(f"An object could not be read: {_pl['error']}")
            self.total_verts = sum(len(_m.get("verts") or [])
                                   for _m in self.meshes.values())
            self.total_polys = sum(len(_m.get("polys") or [])
                                   for _m in self.meshes.values())
        finally:
            try:
                os.unlink(_path)
            except OSError:
                pass

    def _extract_data(self, data_obj, data_cls):
        """What an object shows: mesh, curve, light, ..."""
        if data_cls == "Mesh":
            self.extract_mesh(data_obj)
        elif data_cls == "Curve":
            self.extract_curve(data_obj)
        elif data_cls == "Lamp":
            self.extract_lamp(data_obj)
        elif data_cls == "Camera":
            self.extract_camera(data_obj)
        elif data_cls in ("bArmature", "Armature"):
            self.extract_armature(data_obj)
        elif data_cls == "Lattice":
            self.extract_simple_data(data_obj, "LATTICE")
        elif data_cls == "MetaBall":
            self.extract_simple_data(data_obj, "META")
        elif data_cls == "PointCloud":
            self.extract_simple_data(data_obj, "POINTCLOUD")
        elif data_cls == "Volume":
            self.extract_simple_data(data_obj, "VOLUME")
        elif data_cls in ("GreasePencil", "bGPdata"):
            self.extract_grease_pencil(data_obj)
        elif data_cls == "Speaker":
            self.extract_simple_data(data_obj, "SPEAKER")
        elif data_cls == "LightProbe":
            self.extract_simple_data(data_obj, "LIGHT_PROBE")
        elif data_cls == "Curves":
            self.extract_simple_data(data_obj, "CURVES")
        else:
            self.extract_simple_data(data_obj, data_cls or "DATA")

    def extract_object(self, obj):
        name = obj_name(obj) or "Object"
        type_int = int_val(safe_get(obj, "type"))
        data_obj = safe_get(obj, "data")
        data_cls = type(data_obj).__name__ if data_obj is not None else None
        data_name = obj_name(data_obj) if data_obj is not None else None

        bpy_type = OBJ_TYPE_MAP.get(type_int)
        if bpy_type is None and data_cls:
            bpy_type = DATA_CLASS_TO_BPY.get(data_cls, "EMPTY")
        if bpy_type is None:
            bpy_type = "EMPTY"

        info = {
            "name": name,
            "type_int": type_int, "bpy_type": bpy_type,
            "data_name": data_name, "data_class": data_cls,
            "loc": tuple(safe_get(obj, "loc") or (0, 0, 0)),
            "rot": tuple(safe_get(obj, "rot") or (0, 0, 0)),
            "quat": tuple(safe_get(obj, "quat") or (1, 0, 0, 0)),
            "rotmode": int_val(safe_get(obj, "rotmode"), 1),
            "rot_axis": tuple(safe_get(obj, "rotAxis") or (0, 0, 1)),
            "rot_angle": safe_get(obj, "rotAngle") or 0.0,
            "dloc": tuple(safe_get(obj, "dloc") or (0, 0, 0)),
            "drot": tuple(safe_get(obj, "drot") or (0, 0, 0)),
            "dsize": tuple(safe_get(obj, "dscale") or (1, 1, 1)),
            "scale": tuple(safe_get(obj, "size") or (1, 1, 1)),
            "parent_name": None,
            "parentinv": tuple(safe_get(obj, "parentinv") or ()),
            # Blender 2.50 did not fill in the quaternion
            "fields": [f for f in read_mapped("OBJECT", obj)
                       if f != ("delta_rotation_quaternion", (0.0,) * 4)],
            "materials_obj": [],
            "modifiers": [],
            "constraints": [],
            "idprops": self.extract_idprops(safe_get(obj, "id")),
            "drivers": [],
            "action_name": None,
            "field": read_mapped("FIELD", obj) if int_val(safe_get(
                safe_get(obj, "pd"), "forcefield")) else None,
            "active_material": int_val(safe_get(obj, "actcol")),
            "hide_viewport": safe_get(obj, "hide_viewport"),
            "hide_render": safe_get(obj, "hide_render"),
            "collections": [],
        }
        _rf = int_val(safe_get(obj, "restrictflag"))
        if info["hide_viewport"] is None:
            info["hide_viewport"] = bool(_rf & 1)   # OB_RESTRICT_VIEWPORT
        if info["hide_render"] is None:
            info["hide_render"] = bool(_rf & 4)     # OB_RESTRICT_RENDER
        if ptr_of(obj, "parent"):
            info["parent_name"] = self.reader.name_from_ptr(ptr_of(obj, "parent"))
            info["parent_type"] = int_val(safe_get(obj, "partype")) & 15
            info["parent_bone"] = cstr(safe_get(obj, "parsubstr"))
            info["parent_vertices"] = tuple(
                int_val(safe_get(obj, f)) for f in ("par1", "par2", "par3"))
        # Material slots of the object
        totcol_o = int_val(safe_get(obj, "totcol"))
        if ptr_of(obj, "mat") and totcol_o > 0:
            for p in self.reader.decode_ptr_array(ptr_of(obj, "mat"), totcol_o):
                info["materials_obj"].append(self.reader.name_from_ptr(p))
            # one byte per slot: 1 = material linked to the object itself
            _mb, _mbits = self.reader.block_bytes(ptr_of(obj, "matbits"))
            _mbits = bytes(_mbits or b"").ljust(totcol_o, b"\0")
            info["material_links"] = [
                (i, name) for i, name in enumerate(info["materials_obj"])
                if _mbits[i]]
        # AnimData: action and drivers
        adt = safe_get(obj, "adt")
        if adt is not None:
            if ptr_of(adt, "action"):
                act_obj = self.reader.obj_from_addr(ptr_of(adt, "action"))
                info["action_name"] = obj_name(act_obj)
                info["action_slot"] = int_val(safe_get(adt, "slot_handle"))
            if self.options.get("include_animation", True):
                info["drivers"] = self.extract_drivers(adt)
                info["nla"] = self._extract_nla(adt)
        if self.options.get("include_animation", True):
            info["modifiers"] = self.extract_modifiers(obj)
            info["constraints"] = self.extract_constraints(obj)
        else:
            # Modifiers are no animation: always keep them
            info["modifiers"] = self.extract_modifiers(obj)
            info["constraints"] = self.extract_constraints(obj)

        # Read the data-block
        if data_obj is not None:
            try:
                self._extract_data(data_obj, data_cls)
            except Exception as e:
                self.warn(f"The data '{data_name}' ({data_cls}) could not be "
                          f"read completely: {e}")
        # Rigid body physics of the object
        _rbo = safe_get(obj, "rigidbody_object")
        if _rbo is not None:
            try:
                info["rigid"] = simple_props(_rbo) or None
            except Exception:
                info["rigid"] = None
        # Static pose: bone transforms, custom properties, bone constraints
        _pose_obj = safe_get(obj, "pose")
        if _pose_obj is not None:
            try:
                _pd_all = {}
                for _pc in listbase_items(safe_get(_pose_obj, "chanbase")):
                    _bn = cstr(safe_get(_pc, "name"))
                    if not _bn:
                        continue
                    _entry = {
                        "loc": tuple(safe_get(_pc, "loc") or (0, 0, 0)),
                        "eul": tuple(safe_get(_pc, "eul") or (0, 0, 0)),
                        "quat": tuple(safe_get(_pc, "quat") or (1, 0, 0, 0)),
                        "size": tuple(safe_get(_pc, "size") or (1, 1, 1)),
                        "rotmode": int_val(safe_get(_pc, "rotmode")),
                        "rotaxis": tuple(safe_get(_pc, "rotAxis") or (0, 0, 1)),
                        "rotangle": safe_get(_pc, "rotAngle") or 0.0,
                        "matrix": safe_get(_pc, "pose_mat"),
                    }
                    _prop = safe_get(_pc, "prop")
                    if _prop is not None:
                        _fake_id = type("_FakeID", (), {"properties": _prop})()
                        _entry["props"] = self.extract_idprops(_fake_id) or {}
                    else:
                        _entry["props"] = {}
                    _entry["fields"] = (read_mapped("POSEBONE", _pc)
                                        + self._bone_color(_pc))
                    # 5.0 moved the setting from the bone to the pose
                    _bone = self.reader.obj_from_addr(ptr_of(_pc, "bone"))
                    _entry["hide"] = bool(
                        int_val(safe_get(_pc, "drawflag")) & 2
                        if self.bf.header.version.major >= 5
                        else int_val(safe_get(_bone, "flag")) & 64)
                    _entry["custom_transform"] = cstr(safe_get(
                        safe_get(_pc, "custom_tx"), "name") or b"")
                    _cons_lb = safe_get(_pc, "constraints")
                    if _cons_lb is not None and listbase_items(_cons_lb):
                        _fake_obj = type("_FakeObj", (), {"constraints": _cons_lb})()
                        _entry["constraints"] = self.extract_constraints(_fake_obj)
                    _pd_all[_bn] = _entry
                if _pd_all:
                    info["pose"] = _pd_all
            except Exception as e:
                self.warn(f"Object '{name}': the pose could not be read: {e}")
        # Vertex groups per object (before 4.0: Object.defbase; newer files
        # store them in the mesh, where they are read)
        if data_cls == "Mesh" and data_obj is not None:
            try:
                _db = safe_get(obj, "defbase")
                if _db is not None and safe_get(data_obj, "vertex_group_names") is None:
                    info["vgroup_names"] = [cstr(safe_get(vg, "name"))
                                            for vg in listbase_items(_db)]
            except Exception as e:
                self.warn(f"Object '{name}': the vertex group names could "
                          f"not be read: {e}")
        self.objects_info.append(info)
        return info

    # -- Collections / scenes -------------------------------------------------
    def extract_collections(self):
        # Find the master collections of the scenes (not created as
        # collections)
        masters = set()
        for sc in self.list_struct("Scene"):
            for attr in ("collection", "master_collection"):
                mp = ptr_of(sc, attr)
                if mp:
                    mn = self.reader.name_from_ptr(mp)
                    if mn:
                        masters.add(mn)
        self._master_collections = masters
        for col in self.list_struct("Collection"):
            name = obj_name(col) or "Collection"
            if name in self.collections or name in masters:
                continue
            obj_names = []
            _objs = listbase_items(safe_get(col, "gobject"))
            if not _objs:
                _objs = listbase_items(safe_get(col, "objects"))
            for co in _objs:
                target = safe_get(co, "ob") or safe_get(co, "object")
                nm = obj_name(target)
                if nm:
                    obj_names.append(nm)
            child_names = []
            for ch in listbase_items(safe_get(col, "children")):
                # New: CollectionChild wrapper with .collection; old: the
                # collection itself
                tgt = safe_get(ch, "collection") or ch
                nm = obj_name(tgt)
                if nm and nm not in masters:
                    child_names.append(nm)
            self.collections[name] = {
                "name": name, "objects": obj_names, "children": child_names,
                "fields": read_mapped("COLLECTION", col),
                "idprops": self.extract_idprops(safe_get(col, "id")),
            }
        # Note the membership at the objects
        by_name = {oi["name"]: oi for oi in self.objects_info}
        for cname, cinfo in self.collections.items():
            for oname in cinfo["objects"]:
                oi = by_name.get(oname)
                if oi is not None and cname not in oi["collections"]:
                    oi["collections"].append(cname)

    def _scene_root(self, sc):
        """(object names, collection names) directly in a scene's root."""
        root = safe_get(sc, "master_collection") or safe_get(sc, "collection")
        objs = [obj_name(safe_get(co, "ob"))
                for co in listbase_items(safe_get(root, "gobject"))]
        cols = [obj_name(safe_get(ch, "collection"))
                for ch in listbase_items(safe_get(root, "children"))]
        if root is None:  # before Blender 2.80
            objs = [obj_name(safe_get(b, "object"))
                    for b in listbase_items(safe_get(sc, "base"))]
        return [o for o in objs if o], [c for c in cols if c]

    @staticmethod
    def _scene_extras(sc, render):
        """Output path, preview range and 3D cursor."""
        out = [("render.filepath", cstr(safe_get(render, "pic") or b""))]
        if int_val(safe_get(render, "flag")) & 1:
            out += [("use_preview_range", True),
                    ("frame_preview_start", int_val(safe_get(render, "psfra"))),
                    ("frame_preview_end", int_val(safe_get(render, "pefra")))]
        cursor = safe_get(sc, "cursor")
        place = safe_get(cursor, "location")
        if isinstance(place, tuple) and any(place):
            out.append(("cursor.location", place))
        turn = safe_get(cursor, "rotation_euler")
        if isinstance(turn, tuple) and any(turn):
            out += [("cursor.rotation_mode", "XYZ"),
                    ("cursor.rotation_euler", turn)]
        return [(k, v) for k, v in out if v != ""]

    def _extract_view_layer(self, layer):
        info = {"name": cstr(safe_get(layer, "name")),
                "fields": read_mapped("VIEWLAYER", layer),
                "collections": [], "hidden": [], "active": None,
                "aovs": [(cstr(safe_get(a, "name")),
                          "VALUE" if int_val(safe_get(a, "type")) else "COLOR")
                         for a in listbase_items(safe_get(layer, "aovs"))],
                "lightgroups": [
                    cstr(safe_get(g, "name"))
                    for g in listbase_items(safe_get(layer, "lightgroups"))],
                "idprops": self.extract_idprops(type("_Props", (), {
                    "properties": safe_get(layer, "id_properties"),
                    "system_properties": safe_get(
                        layer, "system_properties")}))}
        for base in listbase_items(safe_get(layer, "object_bases"), 1000000):
            if int_val(safe_get(base, "flag")) & 256:
                info["hidden"].append(obj_name(safe_get(base, "object")))
        active = safe_get(safe_get(layer, "basact"), "object")
        info["active"] = obj_name(active) if active is not None else None

        def walk(items, path, inherited):
            for item in items:
                here = path + (obj_name(safe_get(item, "collection")),)
                flag = int_val(safe_get(item, "flag"))
                props = {"exclude": bool(flag & 16)}
                for prop, bit in (("hide_viewport", 128), ("holdout", 32),
                                  ("indirect_only", 64)):
                    if flag & bit:
                        props[prop] = True
                if props["exclude"] == inherited:
                    del props["exclude"]  # like the collection above it
                if props:
                    info["collections"].append((here, props))
                walk(listbase_items(safe_get(item, "layer_collections")), here,
                     bool(flag & 16))
        for root in listbase_items(safe_get(layer, "layer_collections")):
            walk(listbase_items(safe_get(root, "layer_collections")), (), False)
        return info

    def extract_scenes(self):
        current = None
        for glob in self.list_struct("FileGlobal"):
            current = obj_name(safe_get(glob, "curscene")) or current
        for sc in self.list_struct("Scene"):
            r = safe_get(sc, "r")
            cam_name = None
            if ptr_of(sc, "camera"):
                cam_name = self.reader.name_from_ptr(ptr_of(sc, "camera"))
            world_name = None
            if ptr_of(sc, "world"):
                world_name = self.reader.name_from_ptr(ptr_of(sc, "world"))
            if getattr(self, "rigid_world", None) is None:
                _rw = (safe_get(sc, "rigidbody_world")
                       or safe_get(sc, "rigid_body_world"))
                if _rw is not None:
                    try:
                        self.rigid_world = simple_props(_rw) or None
                    except Exception as e:
                        self.warn(f"The rigid body world could not be read: {e}")
            self.scenes_info.append({
                "name": obj_name(sc),
                "engine": cstr(safe_get(r, "engine")) if r else "",
                "fps": int_val(safe_get(r, "frs_sec") or safe_get(r, "fps"), 24) if r else 24,
                "fps_base": (safe_get(r, "frs_sec_base")
                             if safe_get(r, "frs_sec_base") is not None
                             else safe_get(r, "fps_base")) if r else 1.0,
                "frame_start": int_val(safe_get(r, "sfra"), 1) if r else 1,
                "frame_end": int_val(safe_get(r, "efra"), 250) if r else 250,
                "frame_current": int_val(safe_get(r, "cfra"), 1) if r else 1,
                "res_x": int_val(safe_get(r, "xsch"), 1920) if r else 1920,
                "res_y": int_val(safe_get(r, "ysch"), 1080) if r else 1080,
                "camera": cam_name,
                "world": world_name,
                "fields": [
                    # name of the same view before Blender 2.80
                    (k, "Standard" if v == "Default" and
                     k.endswith("view_transform") else v)
                    for k, v in read_mapped("SCENE", sc)]
                + self._scene_extras(sc, r),
                "curves": self._curve_maps("SCENE", sc),
                "root": self._scene_root(sc),
                "anim": self._extract_anim(sc),
                "compositor": self._compositor(sc),
                "idprops": self.extract_idprops(safe_get(sc, "id")),
                "markers": [
                    (cstr(safe_get(m, "name")), int_val(safe_get(m, "frame")),
                     obj_name(safe_get(m, "camera")))
                    for m in listbase_items(safe_get(sc, "markers"))],
                "view_layers": [
                    self._extract_view_layer(v) for v in
                    listbase_items(safe_get(sc, "view_layers"))],
                "current": obj_name(sc) == current,
            })
        # The active scene comes first: it becomes the startup scene
        self.scenes_info.sort(key=lambda i: not i["current"])
        # World
        for w in self.list_struct("World"):
            wname = obj_name(w) or "World"
            self.worlds[wname] = {
                "name": wname, "fields": read_mapped("WORLD", w),
                "fake_user": has_fake_user(w), "anim": self._extract_anim(w),
                "idprops": self.extract_idprops(safe_get(w, "id")),
                "nodetree": self.extract_nodetree(safe_get(w, "nodetree"))
                if self.options.get("include_nodes", True)
                else {"nodes": [], "links": []}}

    # -- Reading everything ---------------------------------------------------
    # Data-blocks that are not converted: struct name in the file -> text
    NOT_CONVERTED = {
        "MovieClip": "movie clip", "Mask": "mask",
        "CacheFile": "cache file (Alembic, USD)"}

    def _warn_not_converted(self):
        for struct_name, what in self.NOT_CONVERTED.items():
            names = [obj_name(b) for b in self.list_struct(struct_name)]
            if names:
                self.warn(f"Not converted: {what}: " + _some(names))
        linked = [cstr(_stored_value(b, "filepath|name") or b"")
                  for b in self.list_struct("Library")]
        if linked:
            self.warn("Data linked from other files is not converted: "
                      + _some(linked) + ". Make it local in Blender first.")
        for scene in self.list_struct("Scene"):
            editing = safe_get(scene, "ed")
            if editing is not None and listbase_items(
                    safe_get(editing, "seqbase"), 1):
                self.warn(f"Scene '{obj_name(scene)}': the strips of the "
                          "video sequencer are not converted")
        images = [i["name"] for i in self.images.values()
                  if i["filepath"] and not i.get("packed")
                  and i["type"] not in (4, 5)]
        for what, loose in (("image", images),
                            ("font", [n for n, i in self.fonts.items()
                                      if not i["packed"]]),
                            ("sound", [n for n, i in self.sounds.items()
                                       if not i["packed"]])):
            if loose:
                self.warn("Not packed, the script loads it from its file: "
                          f"{what}: " + _some(loose))

    def extract_all(self):
        self.open()
        try:
            self._progress(12, "Parsing file structure")
            if self.options.get("auto_reduce", True):
                try:
                    _tot = 0
                    _mesh_verts = []
                    for _m in self.list_struct("Mesh"):
                        _tv = int_val(safe_get(_m, "totvert"))
                        _tot += _tv
                        _mesh_verts.append((obj_name(_m) or "Mesh", _tv))
                    _given = int(self.options.get("target_verts", 0) or 0)
                    _cap = int(self.options.get("max_verts", 100000000))
                    if _given > 0:
                        _cap = min(_cap, _given)
                    if _tot > _cap and _cap > 0:
                        # Proportional per-mesh shares instead of one global
                        # budget that starves later meshes (empty shells).
                        # Mode 'Alles' has a huge cap and never lands here.
                        self._mesh_caps = _vertex_shares(_mesh_verts, _cap)
                        self._auto_target = _cap
                        self.warn(f"Vertex budget {_cap}: scene declares {_tot} "
                                  f"vertices - meshes are proportionally reduced "
                                  f"to fit (the scope 'Everything' keeps the full geometry).")
                except Exception as e:
                    self.warn(f"The vertex budget could not be shared: {e}")
            # List the data-blocks first (for references)
            for mat in self.list_struct("Material"):
                try:
                    self.extract_material(mat)
                except Exception as e:
                    self.warn(f"A material could not be read: {e}")
            for img in self.list_struct("Image"):
                try:
                    self.extract_image(img)
                except Exception as e:
                    self.warn(f"Image '{obj_name(img)}' could not be read: {e}")
            try:
                self.extract_files()
                for tex in self.list_struct("Tex"):
                    self.extract_texture(tex)
                for part in self.list_struct("ParticleSettings"):
                    self.extract_particles(part)
            except Exception as e:
                self.warn("Textures, particle settings, fonts or sounds "
                          f"could not be read completely: {e}")
            for txt in self.list_struct("Text"):
                try:
                    self.extract_text(txt)
                except Exception as e:
                    self.warn(f"A text could not be read: {e}")
            for act in self.list_struct("bAction"):
                try:
                    self.extract_action(act)
                except Exception as e:
                    self.warn(f"An action could not be read: {e}")
            _objs = self.list_struct("Object")
            _parallel_done = False
            _jobs = _mp_resolve_jobs(self.options)
            if _jobs > 1 and len(_objs) >= 4 and len(self.raw) >= _mp_min_bytes():
                _jobs = min(_jobs, len(_objs))
                # Very large files: limit the workers, because each one holds a
                # copy of the file in memory.
                if len(self.raw) > 512000000:
                    _jobs = min(_jobs, 4)
                elif len(self.raw) > 128000000:
                    _jobs = min(_jobs, 8)
                if _jobs > 1 and self._mp_budget_ok():
                    try:
                        self._extract_objects_parallel(_objs, _jobs)
                        _parallel_done = True
                    except Exception as _mpe:
                        self.warn(f"The worker processes failed ({_mpe}); continued in one process.")
            if not _parallel_done:
                for _oi, o in enumerate(_objs):
                    self._progress(15 + 35 * _oi // len(_objs),
                                   "Reading objects")
                    try:
                        self.extract_object(o)
                    except Exception as e:
                        self.warn(f"An object could not be read: {e}")
            # Other data-blocks that may not belong to an object
            for data_cls in ("Lamp", "Camera", "bArmature", "Armature",
                             "Mesh", "Curve", "Lattice", "MetaBall", "Volume",
                             "PointCloud", "Speaker", "LightProbe",
                             "GreasePencil"):
                for block in self.list_struct(data_cls):
                    try:
                        self._extract_data(block, data_cls)
                    except Exception as e:
                        self.warn(f"The data '{obj_name(block)}' ({data_cls}) "
                                  f"could not be read completely: {e}")
            shown = {o.get("data_name") for o in self.objects_info
                     if o.get("data_class") == "Mesh"}
            keyed = [name for name, m in self.meshes.items()
                     if m["shape_keys"] and name not in shown]
            if keyed:
                self.warn("Shape keys need an object, without one they are "
                          "not exported: mesh " + _some(keyed))
            try:
                self._warn_not_converted()
            except Exception as e:
                self.warn(f"The file could not be checked completely: {e}")
            try:
                self.extract_collections()
            except Exception as e:
                self.warn(f"Collections could not be read: {e}")
            try:
                self.extract_scenes()
            except Exception as e:
                self.warn(f"The scene could not be read: {e}")
            try:
                self._collect_node_groups()
            except Exception as e:
                self.warn(f"Node groups could not be read: {e}")
        finally:
            self.close()

    # =====================================================================
    # CODE GENERATION
    # =====================================================================

    def generate_code(self):
        self._progress(53, "Generating code")
        _drop_comments = bool(self.options.get("kompakt")) or not self.options.get("comments", True)

        class _CodeLines(list):
            """List subclass: without comments (option "comments" off or Compact)
            comment lines are left out, the file then holds only code."""
            def append(self, s):
                if s.lstrip().startswith("#"):
                    if _drop_comments:
                        return
                    # Names from the file end up in comments: a line break
                    # in one would turn the rest into code.
                    s = one_line(s)
                super().append(s)

        L = _CodeLines()
        ap = L.append
        self._animated = []  # (variable, animation) of all data-blocks
        self._actions_done = {}
        self._bindings = []  # modifiers to bind when everything exists
        self._late = []    # settings that refer to blocks created later
        self._ready = {"Image", "NodeTree", "bNodeTree"}
        self._obj_vars = {}
        self._col_vars = {}
        self._object_names = {o["name"] for o in self.objects_info}
        self._prims = {}
        if self.options.get("rekonstruktiv"):
            for _nm, _inf in self.meshes.items():
                _det = self._detect_primitive(_inf)
                if _det:
                    self._prims[_nm] = _det
            if self._prims and not getattr(self, "_prim_warned", False):
                self._prim_warned = True
                self.warnings.append(
                    "Reconstruct mode: %d of %d meshes recognized as exact "
                    "Blender primitives (shorter code)."
                    % (len(self._prims), len(self.meshes)))

        ap("# ============================================================")
        ap("# BLENDER -> CODE")
        ap("# Tested with Blender 4.2, 4.5 and 5.0")
        ap(f"# Source file: {self.filename}")
        ap(f"# Saved with Blender: {self.version_str}")
        ap(f"# Objects: {len(self.objects_info)} | Meshes: {len(self.meshes)} | "
           f"Materials: {len(self.materials)} | Actions: {len(self.actions)} | "
           f"Texts: {len(self.texts)}")
        ap(f"# Vertices in total: {self.total_verts} | Faces: {self.total_polys}")
        if self._truncated:
            ap("# NOTE: the geometry was reduced because of the size limit")
            ap("# (see the TRUNCATED comments at the meshes).")
        if getattr(self, "_prims", None):
            ap(f"# Reconstruct mode: {len(self._prims)} primitives recognized")
        ap("# Run it in a NEW Blender session: it clears the open scene first.")
        ap("# Scripting workspace > paste > Run, or: blender --python FILE.py")
        ap("# Lines starting with 'Not set:' in the console name the settings")
        ap("# that this version of Blender does not accept.")
        ap("# ============================================================")
        ap("import bpy")
        ap("import math")
        if self.options.get("kompakt"):
            ap("import zlib as _zlib")
            ap("import base64 as _b64")
        ap("")
        ap("# --- Clear the open scene ---")
        ap("bpy.ops.wm.read_factory_settings(use_empty=True)")
        ap("")

        body = _CodeLines()
        self._gen_scenes_create(body)
        self._gen_images(body)
        self._gen_textures(body)
        self._gen_node_groups_create(body)
        self._gen_materials(body)
        self._ready.add("Material")
        self._gen_node_groups_fill(body)
        start = len(body)
        self._gen_meshes(body)
        self.mesh_code_size = sum(len(x) + 1 for x in body[start:])
        self._gen_curves(body)
        self._gen_lamps_cameras(body)
        self._gen_simple_data(body)
        self._gen_armatures_data(body)
        self._gen_collections_create(body)
        self._ready.add("Collection")
        self._gen_grease_pencils(body)
        self._gen_objects(body)
        self._ready.add("Object")
        self._gen_particles(body)
        self._gen_armature_bones(body)
        self._gen_modifiers_constraints(body)
        self._gen_rigid_bodies(body)
        self._gen_scene_world(body)
        self._gen_animation(body)
        if self.options.get("include_texts", True):
            self._gen_texts(body)
        if self._late:
            body.append("# --- References to data created above ---")
            for line in self._late:
                body.append(line)
            body.append("")
        if self._bindings:
            body.append("# --- Bind modifiers to their targets ---")
            body += self._bindings + [""]
            self.warn("Modifiers that were bound to a target are bound again "
                      "with the armatures at rest. If they were bound in "
                      "another pose, do it again in Blender.")
        self._ready |= set(DATA_COLLECTIONS)  # nothing is written later on
        self._gen_view_layers(body)
        self._gen_compositor(body)
        self._gen_helpers(L, body)
        L.extend(body)
        if self.options.get("save_blend"):
            _stem = self.filename or "reconstructed"
            if _stem.lower().endswith(".blend"):
                _stem = _stem[:-6]
            _stem = _stem.replace("/", "_").replace("\\", "_") or "reconstructed"
            # not the name of the source file, which would be overwritten
            _out_name = _stem + "_rebuilt.blend"
            ap("")
            ap("try:")
            ap("    import os as _os")
            ap("    _dir = _os.path.dirname(_os.path.abspath(__file__))")
            ap(f"    bpy.ops.wm.save_as_mainfile(filepath=_os.path.join(_dir, {_out_name!r}))")
            ap("except Exception:")
            ap("    try:")
            ap(f"        bpy.ops.wm.save_as_mainfile(filepath={_out_name!r})")
            ap("    except Exception:")
            ap("        pass")
        ap("")
        ap("# End of the script.")
        return "\n".join(L) + "\n"

    # -- Fonts, sounds, textures, particle settings ---------------------------
    def _gen_textures(self, L):
        ap = L.append
        for what, found in (("fonts", self.fonts), ("sounds", self.sounds)):
            if found:
                ap(f"# --- {what.capitalize()} ---")
            for name, info in found.items():
                path = info["path"]
                call = f"_file(bpy.data.{what}, {name!r}, {path!r}"
                data = info["packed"] \
                    if self.options.get("embed_images", True) else None
                if data and len(data) > 64 * 1024 * 1024:
                    self.warn(f"'{name}': {len(data) >> 20} MB of packed data "
                              "are too large to embed.")
                    data = None
                if data:
                    suffix = os.path.splitext(path)[1] or (
                        ".ttf" if what == "fonts" else ".wav")
                    self._emit_base64(ap, f"{call}, {suffix!r}, ", data, ")")
                else:
                    ap(call + ")")
        self._ready |= {"VFont", "bSound"}
        if self.textures:
            ap("# --- Textures (brushes, particles, modifiers) ---")
        for ti, (name, info) in enumerate(self.textures.items()):
            var = f"tex_{ti}"
            ap(f"{var} = bpy.data.textures.new({name!r}, {info['type']!r})")
            self._emit_set(ap, var, info["fields"], f"Texture '{name}'")
            if info["ramp"]:
                self._emit_ramp(ap, var, info["ramp"])
            self._emit_block(ap, var, info)
            self._emit_idprops(ap, var, info["idprops"])
        self._ready.add("Tex")
        ap("")

    @staticmethod
    def _emit_base64(ap, head, data, tail):
        text = base64.b64encode(data).decode("ascii")
        ap(head)
        for i in range(0, len(text), 100):
            ap(f"    {text[i:i + 100]!r}")
        ap(tail)

    def _gen_particles(self, L):
        ap = L.append
        if self.particles:
            ap("# --- Particle settings ---")
        for pi, (name, info) in enumerate(self.particles.items()):
            var = f"part_{pi}"
            ap(f"{var} = bpy.data.particles.new({name!r})")
            self._emit_set(ap, var, info["fields"], f"Particle settings '{name}'")
            self._emit_curve_maps(ap, var, info.get("curves"))
            self._emit_block(ap, var, info)
            self._emit_idprops(ap, var, info["idprops"])
        self._ready.add("ParticleSettings")
        ap("")

    # -- Images ---------------------------------------------------------------
    def _gen_images(self, L):
        if not self.images:
            return
        ap = L.append
        ap("# --- Images ---")
        _suffixes = [(b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"),
                     (b"GIF8", ".gif"), (b"BM", ".bmp"),
                     (b"\x76\x2f\x31\x01", ".exr"), (b"#?", ".hdr")]
        for ii, info in enumerate(self.images.values()):
            if info["type"] in (4, 5):  # Render Result, Viewer Node
                continue
            packed = info.get("packed") \
                if self.options.get("embed_images", True) else None
            if packed and len(packed) > 64 * 1024 * 1024:
                self.warn(f"Image '{info['name']}': {len(packed) >> 20} MB of "
                          "packed data are too large to embed.")
                packed = None
            args = [repr(info["name"]), repr(info["size"] or (64, 64))]
            if info["filepath"]:
                args.append(f"path={info['filepath']!r}")
            if info["colorspace"]:
                args.append(f"colorspace={info['colorspace']!r}")
            if info["alpha_mode"]:
                args.append(f"alpha={info['alpha_mode']!r}")
            if info["source"] == 4 and not packed:
                args.append(f"generated={info['generated']!r}")
            if not packed:
                ap(f"_image({', '.join(args)})")
                continue
            suffix = next((suf for magic, suf in _suffixes
                           if packed.startswith(magic)), ".png")
            args += [f"suffix={suffix!r}", "data=("]
            ap(f"_image({', '.join(args)}")
            text = base64.b64encode(packed).decode("ascii")
            for start in range(0, len(text), 100):
                ap(f"    {text[start:start + 100]!r}")
            ap("))")
        ap("")

    # -- Materials / nodes ----------------------------------------------------
    def _gen_materials(self, L):
        if not self.materials:
            return
        ap = L.append
        ap("# --- Materials ---")
        for mi, (name, info) in enumerate(self.materials.items()):
            mv = f"mat_{mi}"
            ap(f"{mv} = bpy.data.materials.new(name={name!r})")
            if info.get("diffuse_color") and not _same_value(
                    info["diffuse_color"], (0.8, 0.8, 0.8, 1.0)):
                ap(f"{mv}.diffuse_color = {vec_repr(info['diffuse_color'], 4)}")
            self._emit_set(ap, mv, info["fields"], f"Material '{name}'")
            self._emit_block(ap, mv, info)
            if info["nodetree"].get("nodes"):
                self._gen_node_tree(L, info["nodetree"], f"nt_m{mi}", f"m{mi}", mv)
            self._emit_idprops(ap, mv, info.get("idprops"))
            ap("")

    def _gen_helpers(self, L, body):
        text = "\n".join(line for line in body
                         if not line.lstrip().startswith(("#", "'", '"')))
        used = {h for h in SCRIPT_HELPERS if h + "(" in text}
        for h in list(used):
            used.update(SCRIPT_HELPER_NEEDS.get(h, ()))
        for name, code in SCRIPT_HELPERS.items():
            if name in used:
                for line in code.strip("\n").split("\n"):
                    L.append(line)
                L.append("")
                L.append("")

    # -- Setting properties -----------------------------------------------
    def _value_code(self, v):
        """Python literal for a mapped value (see read_mapped)."""
        if isinstance(v, frozenset):
            return repr(set(sorted(v))) if len(v) < 2 else (
                "{" + ", ".join(map(repr, sorted(v))) + "}")
        if isinstance(v, tuple):
            if v and isinstance(v[0], str):
                return repr(list(v))  # alternatives
            return "(" + ", ".join(map(self._value_code, v)) + (
                ",)" if len(v) == 1 else ")")
        if isinstance(v, float):
            return fnum(v)
        return repr(v)

    def _ref_code(self, ref):
        """(expression, available now) for a DataRef; (None, _) if that
        kind of data is not part of the output."""
        coll = DATA_COLLECTIONS.get(ref.cls)
        known = {"Object": self._object_names,
                 "NodeTree": self.node_groups, "bNodeTree": self.node_groups,
                 "Collection": self.collections}.get(ref.cls)
        if coll is None or (known is not None and ref.name not in known):
            return None, False
        if ref.cls == "Object" and ref.name in self._obj_vars:
            return self._obj_vars[ref.name], True
        if ref.cls == "Collection" and ref.name in self._col_vars:
            return self._col_vars[ref.name], True
        return f"bpy.data.{coll}.get({ref.name!r})", ref.cls in self._ready

    def _split_refs(self, items, what):
        """[(key, value)] -> (settable now, settable at the end) with values
        as code. References that cannot be resolved are reported."""
        now, later = [], []
        for key, v in items:
            if isinstance(v, DataRef):
                code, ready = self._ref_code(v)
                if code is None:
                    self.warn(f"{what}: '{key}' uses {v.cls} '{v.name}', "
                              "which is not exported.")
                    continue
                (now if ready else later).append((key, code))
            else:
                now.append((key, self._value_code(v)))
        return now, later

    @staticmethod
    def _call_lines(head, items, tail=")"):
        """`head{key: value, ...}tail`, wrapped to readable lines."""
        parts = [f"{k!r}: {v}" for k, v in items]
        one = f"{head}{{{', '.join(parts)}}}{tail}"
        if len(one) <= 110:
            return [one]
        lines, cur = [head + "{"], "   "
        for part in parts:
            if len(cur) + len(part) > 106 and cur.strip():
                lines.append(cur)
                cur = "   "
            cur += " " + part + ","
        lines += [cur, "}" + tail]
        return lines

    @staticmethod
    def _emit_items(ap, head, items, tail):
        """`head` + comma separated items + `tail`, wrapped."""
        lines, cur = [], ""
        for item in items:
            if len(cur) + len(item) > 104:
                lines.append(cur)
                cur = ""
            cur += item + ", "
        cur = cur.rstrip(", ")
        if not lines:
            ap(head + cur + tail)
            return
        ap(head)
        for line in lines + [cur]:
            ap("    " + line)
        ap(tail)

    def _emit_set(self, ap, var, fields, what="", indent=""):
        """Write a _set() call for mapped fields (see read_mapped)."""
        fields = sorted(fields, key=lambda f: SET_FIRST.get(f[0], 99))
        now, later = self._split_refs(fields, what or var)
        if now:
            for line in self._call_lines(f"_set({var}, ", now):
                ap(indent + line)
        if later:
            self._late += self._call_lines(f"_set({var}, ", later)

    def _emit_fields_call(self, ap, head, fields, what):
        """head{...}) with the fields as dict; references are set later."""
        now, later = self._split_refs(fields, what)
        for line in self._call_lines(head, now):
            ap(line)
        if later:
            self._late += self._call_lines(head, later)

    def _emit_block(self, ap, var, info):
        """What all data-blocks have in common."""
        if info.get("fake_user"):
            ap(f"{var}.use_fake_user = True")
        self._animated.append((var, info.get("anim")))

    @staticmethod
    def _emit_ramp(ap, var, ramp):
        stops = ", ".join(f"({fnum(p)}, {vec_repr(c)})"
                          for p, c in ramp["stops"])
        ap(f"_ramp({var}, [{stops}], {ramp['color_mode']!r}, "
           f"{ramp['interpolation']!r}, {ramp['hue_interpolation']!r})")

    def _emit_idprops(self, ap, var, props):
        for k, v in (props or {}).items():
            if k.startswith("cycles") and isinstance(v, dict):
                items = [(n, prop_repr(x)) for n, x in v.items()
                         if x is not None and not isinstance(x, (dict, DataRef))]
                if items:
                    for line in self._call_lines(f"_cycles({var}, {k!r}, ", items):
                        ap(line)
                continue
            if isinstance(v, DataRef):
                code, ready = self._ref_code(v)
                if code:
                    (ap if ready else self._late.append)(f"{var}[{k!r}] = {code}")
            elif v is not None:
                ap(f"{var}[{k!r}] = {prop_repr(v)}")

    # -- Node trees -------------------------------------------------------
    @staticmethod
    def _socket_key(node, sockets, index):
        """How the script finds a socket: position for node groups,
        otherwise the identifier, which is unique within a node."""
        sock = node[sockets][index]
        if node["idname"] in SOCKETS_BY_POSITION or \
                node.get("file_slots") is not None:
            return index
        if node.get("items") or node.get("pair") is not None:
            return (index, sock["name"]) if sock["name"] else index
        key = sock.get("renamed") or sock["identifier"] or sock["name"]
        if node["idname"] == "ShaderNodeBsdfPrincipled" and \
                sockets == "inputs" and key in PRINCIPLED_RENAMED:
            key += "|" + PRINCIPLED_RENAMED[key]
        new = SOCKETS_RENAMED.get(node["idname"], ({}, {}))[
            sockets == "outputs"].get(key)
        return f"{key}|{new}" if new else key

    def _gen_node_tree(self, L, tree, ntv, prefix, owner_var=None):
        ap = L.append
        if owner_var:
            ap(f"{owner_var}.use_nodes = True")
            ap(f"{ntv} = {owner_var}.node_tree")
            ap(f"{ntv}.nodes.clear()")
        self._animated.append((ntv, tree.get("anim")))
        nodes = {}
        zones, values = [], []  # items first, then values of these nodes
        for ni, node in enumerate(tree.get("nodes", [])):
            if node.get("skip"):
                continue
            nv = f"node_{prefix}_{ni}"
            nodes[node["name"]] = (nv, node)
            idname = node["idname"] or "ShaderNodeBsdfPrincipled"
            what = f"Node '{node['name']}'"
            if idname in NODE_ITEMS and idname not in (
                    "GeometryNodeViewer", "CompositorNodeOutputFile") and \
                    "items" not in node:
                self.warn(f"{what} ({idname}): its items could not be read; "
                          "check this node and its links.")
            fields = list(node.get("fields") or [])
            if node.get("group"):
                fields.append(("node_tree", DataRef("NodeTree", node["group"])))
            now, later = self._split_refs(fields, what)
            loc = vec_repr(tuple(node.get("location") or (0, 0))[:2])
            for line in self._call_lines(
                    f"{nv} = _node({ntv}, {idname!r}, {node['name']!r}, "
                    f"{loc}, ", now):
                ap(line)
            if later:
                self._late += self._call_lines(f"_set({nv}, ", later)
            if node.get("ramp"):
                self._emit_ramp(ap, nv, node["ramp"])
            if node.get("curves"):
                self._emit_curve_map(ap, nv, node["curves"],
                                     node.get("curve_props"))
            for rna, rows, _ids in node.get("items", ()):
                self._emit_items(
                    zones.append, f"_items({nv}, {rna!r}, [",
                    [repr((args, dict(props))) for args, props in rows], "])")
            for i, sock in enumerate(node["inputs"]):
                entry = self._menu_entry(tree, node, i, sock.get("menu"))
                if entry:
                    (self._late if node.get("group") or idname in (
                        "NodeReroute", "GeometryNodeSwitch")
                     else values).append(
                        f"_inputs({nv}, {{{self._socket_key(node, 'inputs', i)!r}"
                        f": {entry[0]!r}}})")
            if node.get("view_layer") is not None:
                scene = next((v.name for k, v in node.get("fields") or ()
                              if k == "scene" and v), None)
                layers = next((sc.get("view_layers") for sc in self.scenes_info
                               if sc["name"] == scene), None) or ()
                if node["view_layer"] < len(layers):
                    name = layers[node["view_layer"]]["name"]
                    ap(f"_set({nv}, {{'layer': {name!r}}})")
            if node.get("file_slots") is not None:
                self._emit_items(
                    ap, f"_file_slots({nv}, [",
                    [repr(slot) for slot in node["file_slots"]], "])")
            put = values.append if node.get("items") or \
                node.get("pair") is not None else ap
            for sockets, tail in (("inputs", ")"), ("outputs", ", 'outputs')")):
                vals = [(self._socket_key(node, sockets, i), s["default"])
                        for i, s in enumerate(node.get(sockets, []))
                        if s["default"] is not None and
                        node.get("file_slots") is None and not (
                            s["identifier"] == "Alpha" and s["default"] == 1
                            and node["idname"] == "CompositorNodeComposite")]
                now, later = self._split_refs(vals, what)
                if now:
                    for line in self._call_lines(f"_inputs({nv}, ", now, tail):
                        put(line)
                if later:
                    self._late += self._call_lines(f"_inputs({nv}, ", later, tail)
        for line in zones:
            ap(line)
        by_id = {node["id"]: nv for nv, node in nodes.values()}
        for nv, node in nodes.values():
            if node.get("pair") is not None and node["pair"] in by_id:
                ap(f"{nv}.pair_with_output({by_id[node['pair']]})")
        for line in values:
            ap(line)
        for nv, node in nodes.values():
            if node.get("parent") in nodes:
                ap(f"_set({nv}, {{'parent': {nodes[node['parent']][0]}}})")
        for fn, fi, tn, ti in tree.get("links", []):
            if fn in nodes and tn in nodes:
                (fv, fnode), (tv, tnode) = nodes[fn], nodes[tn]
                ap(f"_link({ntv}, {fv}, {self._socket_key(fnode, 'outputs', fi)!r}, "
                   f"{tv}, {self._socket_key(tnode, 'inputs', ti)!r})")
        ap("")

    def _gen_node_groups_create(self, L):
        """All groups with their interface first: groups can contain groups."""
        if not self.node_groups:
            return
        ap = L.append
        ap("# --- Node groups ---")
        for gi, (name, tree) in enumerate(self.node_groups.items()):
            kind = tree.get("idname")
            if not kind:
                kind = ("GeometryNodeTree" if any(
                    n["idname"].startswith("GeometryNode")
                    for n in tree["nodes"]) else "ShaderNodeTree")
            ap(f"group_{gi} = bpy.data.node_groups.new({name!r}, {kind!r})")
            if tree.get("fake_user"):
                ap(f"group_{gi}.use_fake_user = True")
            panels, inputs = list(tree.get("panels", [])), 0
            for si, sock in enumerate(tree.get("interface", []) + [None]):
                for pi, panel in enumerate(panels):
                    if panel["before"] == si:
                        parent = "" if panel["parent"] is None else \
                            f", panel_{gi}_{panel['parent']}"
                        ap(f"panel_{gi}_{pi} = _panel(group_{gi}, "
                           f"{panel['name']!r}, {panel['description']!r}, "
                           f"{panel['closed']}{parent})")
                if sock is None:
                    break
                stype = sock.get("socket_type") or "NodeSocketGeometry"
                for in_out, bit in (("INPUT", 1), ("OUTPUT", 2)):
                    if not sock.get("flag", 1) & bit:
                        continue
                    default = sock.get("default") if bit == 1 else None
                    tail = "" if default is None else ", " + self._value_code(default)
                    if sock.get("props"):
                        tail = (tail or ", None") + ", {" + ", ".join(
                            f"{k!r}: {prop_repr(v)}" for k, v in sock["props"]) + "}"
                    if sock.get("panel") is not None:
                        tail += f", panel=panel_{gi}_{sock['panel']}"
                    if bit == 1:
                        entry = self._menu_of_group(
                            tree, sock["identifier"], sock.get("menu"))
                        if entry:
                            self._late.append(
                                f"_menu(group_{gi}, {inputs}, {entry[0]!r})")
                        inputs += 1
                    ap(f"_interface(group_{gi}, {sock['name']!r}, {in_out!r}, "
                       f"{stype!r}{tail})")
        ap("")

    def _gen_node_groups_fill(self, L):
        for gi, tree in enumerate(self.node_groups.values()):
            if tree["idname"] != "CompositorNodeTree":
                self._gen_node_tree(L, tree, f"group_{gi}", f"g{gi}")

    def _compositor_trees(self):
        return [t for t in self.node_groups.values()
                if t["idname"] == "CompositorNodeTree"] + [
            sc["compositor"]["tree"] for sc in self.scenes_info
            if (sc.get("compositor") or {}).get("tree")]

    def _gen_compositor(self, L):
        """After the view layers: they decide which outputs a Render Layers
        node has."""
        if not self._compositor_trees() and not any(
                sc.get("compositor") for sc in self.scenes_info):
            return
        L.append("# --- Compositor ---")
        self._late, animated = [], len(self._animated)
        for gi, tree in enumerate(self.node_groups.values()):
            if tree["idname"] == "CompositorNodeTree":
                self._gen_node_tree(L, tree, f"group_{gi}", f"g{gi}")
        for si, sc in enumerate(self.scenes_info):
            comp = sc.get("compositor") or {}
            if comp.get("group") in self.node_groups:
                gi = list(self.node_groups).index(comp["group"])
                L.append(f"_set(scene_{si}, {{'compositing_node_group': "
                         f"group_{gi}}})")
            elif comp.get("tree"):
                L.append(f"nt_s{si} = _compositor(scene_{si}, {comp['use']})")
                self._gen_node_tree(L, comp["tree"], f"nt_s{si}", f"s{si}")
        for var, anim in self._animated[animated:]:
            self._emit_anim(L.append, var, anim)
        for line in self._late:
            L.append(line)
        L.append("")

    # -- Finding primitives for the scope 'Reconstructive' --------------------
    @staticmethod
    def _prim_key(v):
        return (round(float(v[0]), 4), round(float(v[1]), 4),
                round(float(v[2]), 4))

    @staticmethod
    def _prim_close(a, b, tol=2e-3):
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))

    _ICO_BASE = [
        (0.0, 0.0, -1.0), (0.7236, -0.52572, -0.447215),
        (-0.276385, -0.85064, -0.447215), (-0.894425, 0.0, -0.447215),
        (-0.276385, 0.85064, -0.447215), (0.7236, 0.52572, -0.447215),
        (0.276385, -0.85064, 0.447215), (-0.7236, -0.52572, 0.447215),
        (-0.7236, 0.52572, 0.447215), (0.276385, 0.85064, 0.447215),
        (0.894425, 0.0, 0.447215), (0.0, 0.0, 1.0)]
    _ico_faces_cache = None

    @classmethod
    def _ico_generate(cls, subdiv, radius):
        import math as _m
        base = cls._ICO_BASE
        if cls._ico_faces_cache is None:
            def _d2(a, b):
                return sum((a[i] - b[i]) ** 2 for i in range(3))
            dmin = min(_d2(base[i], base[j])
                       for i in range(len(base)) for j in range(i + 1, len(base)))
            faces = []
            for i in range(len(base)):
                for j in range(i + 1, len(base)):
                    if abs(_d2(base[i], base[j]) - dmin) > 1e-4:
                        continue
                    for k in range(j + 1, len(base)):
                        if (abs(_d2(base[i], base[k]) - dmin) <= 1e-4
                                and abs(_d2(base[j], base[k]) - dmin) <= 1e-4):
                            faces.append((i, j, k))
            cls._ico_faces_cache = faces
        verts = list(base)
        faces = list(cls._ico_faces_cache)
        for _ in range(subdiv - 1):
            cache = {}

            def _mid(a, b, _verts=verts, _cache=cache):
                key = (a, b) if a < b else (b, a)
                if key not in _cache:
                    pa, pb = _verts[a], _verts[b]
                    _cache[key] = len(_verts)
                    _verts.append(((pa[0] + pb[0]) / 2.0,
                                   (pa[1] + pb[1]) / 2.0,
                                   (pa[2] + pb[2]) / 2.0))
                return _cache[key]

            newfaces = []
            for (a, b, c) in faces:
                ab, bc, ca = _mid(a, b), _mid(b, c), _mid(c, a)
                newfaces += [(a, ab, ca), (b, bc, ab), (c, ca, bc),
                             (ab, bc, ca)]
            faces = newfaces
        # Blender divides linearly and only then normalizes to the radius
        gen = []
        for (x, y, z) in verts:
            ln = _m.sqrt(x * x + y * y + z * z) or 1.0
            s = radius / ln
            gen.append((x * s, y * s, z * s))
        return gen, [list(f) for f in faces]

    def _detect_primitive(self, info):
        # Recognizes exact Blender primitives (cube, sphere, cylinder, cone,
        # torus, plane, circle). Returns (operator, parameters, label) or None.
        # The check is strict: the generated vertices and polygons must match
        # the file exactly (4 decimals), otherwise the exact vertex lists are
        # written.
        verts = info.get("verts")
        if not verts or len(verts) != info.get("totvert"):
            return None
        # The operators do not always create vertices and faces in the same
        # order, so nothing may be stored per vertex, edge, face or corner.
        sharp, layers = info.get("sharp_face") or [], info.get("uv_layers")
        polys = info.get("polys") or []
        if any(info.get(k) for k in ("attributes", "color_attributes",
                                     "shape_keys")) \
                or any(info.get("vgroup_weights") or ()) \
                or any((info.get("edges") or {}).get("data", {}).values()) \
                or any(info.get("material_indices") or ()) \
                or any(sharp) != all(sharp):
            return None
        try:
            found = self._detect_primitive_inner(verts, polys)
            if found and layers and self.options.get("include_uvs", True) \
                    and (len(layers) > 1 or layers[0][0] != "UVMap" or not
                         _default_uvs(found[0], verts, polys, layers[0][1])):
                return None
            return found
        except Exception:
            return None

    def _detect_primitive_inner(self, verts, polys):
        import math as _m
        close = self._prim_close
        pkey = self._prim_key
        keys = [pkey(v) for v in verts]
        if len(set(keys)) != len(keys):
            return None
        keyset = set(keys)
        polysets = set()
        for p in polys:
            polysets.add(frozenset(keys[i] for i in p))
        if len(polysets) != len(polys):
            return None
        nv = len(verts)
        vs = [(float(v[0]), float(v[1]), float(v[2])) for v in verts]

        def matches(gen_verts, gen_polys):
            if len(gen_verts) != nv or len(gen_polys) != len(polys):
                return False
            gkeys = [pkey(v) for v in gen_verts]
            if set(gkeys) == keyset:
                gpoly = set(frozenset(gkeys[i] for i in p) for p in gen_polys)
                if gpoly == polysets:
                    return True
            # Tolerance for rounding at the 4th decimal: each generated vertex
            # is matched with its nearest real vertex (search in a cell grid,
            # tolerance 2.5e-4).
            _tol2 = 2.5e-4 ** 2
            _cell = 1e-3
            _buckets = {}
            for _ai, _av in enumerate(vs):
                _ck = (int(_m.floor(_av[0] / _cell)),
                       int(_m.floor(_av[1] / _cell)),
                       int(_m.floor(_av[2] / _cell)))
                _buckets.setdefault(_ck, []).append(_ai)
            _used = [False] * nv
            _amap = [None] * len(gen_verts)
            for _gi, _gv in enumerate(gen_verts):
                _gx, _gy, _gz = float(_gv[0]), float(_gv[1]), float(_gv[2])
                _cx = int(_m.floor(_gx / _cell))
                _cy = int(_m.floor(_gy / _cell))
                _cz = int(_m.floor(_gz / _cell))
                _best = None
                _bestd = _tol2
                for _dx in (-1, 0, 1):
                    for _dy in (-1, 0, 1):
                        for _dz in (-1, 0, 1):
                            for _ai in _buckets.get((_cx + _dx, _cy + _dy,
                                                     _cz + _dz), ()):
                                if _used[_ai]:
                                    continue
                                _av = vs[_ai]
                                _d = ((_av[0] - _gx) ** 2 + (_av[1] - _gy) ** 2
                                      + (_av[2] - _gz) ** 2)
                                if _d < _bestd:
                                    _bestd = _d
                                    _best = _ai
                if _best is None:
                    return False
                _used[_best] = True
                _amap[_gi] = _best
            _gpoly = set(frozenset(keys[_amap[i]] for i in p)
                         for p in gen_polys)
            return _gpoly == polysets

        def ring_fit(ring):
            n = len(ring)
            if n < 3:
                return None
            cx = sum(v[0] for v in ring) / n
            cy = sum(v[1] for v in ring) / n
            if abs(cx) > 5e-4 or abs(cy) > 5e-4:
                return None
            angs = []
            r0 = None
            for v in ring:
                dx, dy = v[0] - cx, v[1] - cy
                r = _m.hypot(dx, dy)
                if r0 is None:
                    r0 = r
                elif not close(r, r0, 1e-3):
                    return None
                angs.append(_m.atan2(dy, dx))
            angs.sort()
            step = 2 * _m.pi / n
            for i in range(n):
                a = angs[i]
                b = angs[(i + 1) % n] + (2 * _m.pi if i == n - 1 else 0.0)
                if abs((b - a) - step) > 2e-3:
                    return None
            return (n, r0, angs[0])

        def ring_gen(n, r, z, a0):
            return [(r * _m.cos(a0 + 2 * _m.pi * i / n),
                     r * _m.sin(a0 + 2 * _m.pi * i / n), z) for i in range(n)]

        # ---- Cube ------------------------------------------------------
        if nv == 8 and len(polys) == 6:
            axes = []
            ok = True
            for ax in range(3):
                vals = sorted(set(k[ax] for k in keys))
                if len(vals) != 2:
                    ok = False
                    break
                axes.append(((vals[0] + vals[1]) / 2.0,
                             (vals[1] - vals[0]) / 2.0))
            if ok and all(abs(c) < 5e-4 for c, _ in axes) and \
                    all(h > 0 for _, h in axes):
                a, b, c = axes[0][1], axes[1][1], axes[2][1]
                gen = []
                pos = {}
                for sx in (-1, 1):
                    for sy in (-1, 1):
                        for sz in (-1, 1):
                            pos[(sx, sy, sz)] = len(gen)
                            gen.append((sx * a, sy * b, sz * c))
                gp = []
                for ax_i in range(3):
                    for sgn in (1, -1):
                        gp.append([pos[k] for k in pos if k[ax_i] == sgn])
                if matches(gen, gp):
                    params = f"size={fnum(2 * a)}"
                    if abs(b / a - 1) > 1e-4 or abs(c / a - 1) > 1e-4:
                        params += f", scale=({fnum(b / a)}, {fnum(c / a)}, 1)"
                    return ("primitive_cube_add", params, "Wuerfel")

        # ---- Plane ----------------------------------------------------------
        if nv == 4 and len(polys) == 1 and len(polys[0]) == 4:
            if all(abs(v[2]) < 1e-6 for v in vs):
                xs = sorted(set(k[0] for k in keys))
                ys = sorted(set(k[1] for k in keys))
                if len(xs) == 2 and len(ys) == 2:
                    a = (xs[1] - xs[0]) / 2.0
                    b = (ys[1] - ys[0]) / 2.0
                    if (abs(a - b) <= 1e-3 * max(a, b)
                            and abs(xs[0] + xs[1]) < 1e-3
                            and abs(ys[0] + ys[1]) < 1e-3):
                        gen = [(-a, -b, 0.0), (a, -b, 0.0),
                               (a, b, 0.0), (-a, b, 0.0)]
                        if matches(gen, [[0, 1, 2, 3]]):
                            return ("primitive_plane_add",
                                    f"size={fnum(2 * a)}", "Ebene")

        # ---- Circle (all vertices in one plane z~0) -------------------------
        zmin = min(v[2] for v in vs)
        zmax = max(v[2] for v in vs)
        if abs(zmax - zmin) < 1e-4:
            centers = [v for v in vs if _m.hypot(v[0], v[1]) < 1e-4]
            ring = [v for v in vs if _m.hypot(v[0], v[1]) >= 1e-4]
            rf = ring_fit(ring)
            if rf:
                n, r, a0 = rf
                base = ring_gen(n, r, 0.0, a0)
                if not centers and not polys and matches(base, []):
                    return ("primitive_circle_add",
                            f"vertices={n}, radius={fnum(r)}, "
                            f"fill_type='NOTHING'", "Kreis offen")
                if not centers and len(polys) == 1 and \
                        len(polys[0]) == n and matches(base, [list(range(n))]):
                    return ("primitive_circle_add",
                            f"vertices={n}, radius={fnum(r)}, "
                            f"fill_type='NGON'", "Kreis")
                if len(centers) == 1 and len(polys) == n and \
                        all(len(p) == 3 for p in polys):
                    gen = base + [(0.0, 0.0, 0.0)]
                    gp = [[n, i, (i + 1) % n] for i in range(n)]
                    if matches(gen, gp):
                        return ("primitive_circle_add",
                                f"vertices={n}, radius={fnum(r)}, "
                                f"fill_type='TRIFAN'", "Kreis TRIFAN")

        # ---- Sort planes for cylinder/cone/sphere ---------------------------
        levels = {}
        for v in vs:
            levels.setdefault(round(v[2], 4), []).append(v)

        # ---- Cylinder / cone (exactly two z planes) -------------------------
        if len(levels) == 2:
            zs_sorted = sorted(levels)
            lv = [levels[z] for z in zs_sorted]
            h = zs_sorted[1] - zs_sorted[0]

            def split_level(lvv):
                ctr = [v for v in lvv if _m.hypot(v[0], v[1]) < 1e-4]
                ring = [v for v in lvv if _m.hypot(v[0], v[1]) >= 1e-4]
                return ring, ctr

            ring0, ctr0 = split_level(lv[0])
            ring1, ctr1 = split_level(lv[1])
            rf0 = ring_fit(ring0) if len(ring0) >= 3 else None
            rf1 = ring_fit(ring1) if len(ring1) >= 3 else None

            if rf0 and rf1 and rf0[0] == rf1[0]:
                n, r0, a0 = rf0
                r1 = rf1[1]
                is_cyl = close(r0, r1, 1e-3)
                fill = None
                if len(polys) == n and not ctr0 and not ctr1:
                    fill = "NOTHING"
                elif len(polys) == n + 2 and not ctr0 and not ctr1:
                    fill = "NGON"
                elif len(polys) == 3 * n and len(ctr0) == 1 and len(ctr1) == 1:
                    fill = "TRIFAN"
                if fill:
                    rr1 = r0 if is_cyl else r1
                    gen = ring_gen(n, r0, -h / 2, a0) + \
                        ring_gen(n, rr1, h / 2, a0)
                    gp = [[i, (i + 1) % n, n + (i + 1) % n, n + i]
                          for i in range(n)]
                    if fill == "NGON":
                        gp.append(list(range(n)))
                        gp.append(list(range(n, 2 * n)))
                    elif fill == "TRIFAN":
                        cb = len(gen)
                        gen.append((0.0, 0.0, -h / 2))
                        ct = len(gen)
                        gen.append((0.0, 0.0, h / 2))
                        for i in range(n):
                            gp.append([cb, i, (i + 1) % n])
                            gp.append([ct, n + (i + 1) % n, n + i])
                    if matches(gen, gp):
                        if is_cyl:
                            params = f"vertices={n}, radius={fnum(r0)}, " \
                                     f"depth={fnum(h)}"
                            if fill != "NGON":
                                params += f", end_fill_type={fill!r}"
                            return ("primitive_cylinder_add", params,
                                    f"Zylinder {fill}")
                        params = f"vertices={n}, radius1={fnum(r0)}, " \
                                 f"radius2={fnum(r1)}, depth={fnum(h)}"
                        if fill != "NGON":
                            params += f", end_fill_type={fill!r}"
                        return ("primitive_cone_add", params, f"Kegel {fill}")

            elif rf0 and not rf1 and len(lv[1]) == 1 and len(ctr1) == 1:
                # Cone with the tip on top (radius2 = 0)
                n, r0, a0 = rf0
                fill = None
                if len(polys) == n and not ctr0:
                    fill = "NOTHING"
                elif len(polys) == n + 1 and not ctr0:
                    fill = "NGON"
                elif len(polys) == 2 * n and len(ctr0) == 1:
                    fill = "TRIFAN"
                if fill:
                    gen = ring_gen(n, r0, -h / 2, a0)
                    apex = len(gen)
                    gen.append((0.0, 0.0, h / 2))
                    gp = [[i, (i + 1) % n, apex] for i in range(n)]
                    if fill == "NGON":
                        gp.append(list(range(n)))
                    elif fill == "TRIFAN":
                        cb = len(gen)
                        gen.append((0.0, 0.0, -h / 2))
                        for i in range(n):
                            gp.append([cb, (i + 1) % n, i])
                    if matches(gen, gp):
                        params = f"vertices={n}, radius1={fnum(r0)}, " \
                                 f"radius2=0, depth={fnum(h)}"
                        if fill != "NGON":
                            params += f", end_fill_type={fill!r}"
                        return ("primitive_cone_add", params,
                                f"Kegel spitz {fill}")

        # ---- UV sphere / ellipsoid (aligned axes) ---------------------------
        if len(levels) >= 3:
            zs_sorted = sorted(levels)
            bot = levels[zs_sorted[0]]
            top = levels[zs_sorted[-1]]
            if len(bot) == 1 and len(top) == 1:
                pb, pt = bot[0], top[0]
                if (_m.hypot(pb[0], pb[1]) < 1e-4
                        and _m.hypot(pt[0], pt[1]) < 1e-4):
                    c_z = max(abs(pb[2]), abs(pt[2]))
                    if c_z > 0 and close(abs(pb[2]), abs(pt[2]), 1e-3):
                        n = None
                        ok = True
                        a_est = None
                        b_est = None
                        lvl0 = None
                        _best_sph2 = -1.0
                        _ests = []
                        for z in zs_sorted[1:-1]:
                            lv = levels[z]
                            if n is None:
                                n = len(lv)
                                lvl0 = lv
                            if len(lv) != n or n < 3:
                                ok = False
                                break
                            _zavg = sum(float(v[2]) for v in lv) / len(lv)
                            cz = max(-1.0, min(1.0, _zavg / c_z))
                            sph2 = max(1e-12, 1.0 - cz * cz)
                            a_lv = _m.sqrt(2.0 * sum(v[0] * v[0] for v in lv)
                                           / (n * sph2))
                            b_lv = _m.sqrt(2.0 * sum(v[1] * v[1] for v in lv)
                                           / (n * sph2))
                            _ests.append((a_lv, b_lv))
                            if sph2 > _best_sph2:
                                _best_sph2 = sph2
                                a_est, b_est = a_lv, b_lv
                        if ok:
                            for a_lv, b_lv in _ests:
                                if not (close(a_lv, a_est, 2e-3)
                                        and close(b_lv, b_est, 2e-3)):
                                    ok = False
                                    break
                        if ok and n and a_est and lvl0:
                            rc = len(zs_sorted) - 1
                            a0 = _m.atan2(lvl0[0][1] / b_est, lvl0[0][0] / a_est)
                            gen = [(0.0, 0.0, c_z), (0.0, 0.0, -c_z)]
                            rings = []
                            for j in range(1, rc):
                                ph = _m.pi * j / rc
                                cz = _m.cos(ph)
                                sph = _m.sin(ph)
                                ridx = []
                                for i in range(n):
                                    ang = a0 + 2 * _m.pi * i / n
                                    ridx.append(len(gen))
                                    gen.append((a_est * sph * _m.cos(ang),
                                                b_est * sph * _m.sin(ang),
                                                c_z * cz))
                                rings.append(ridx)
                            gp = []
                            for i in range(n):
                                gp.append([0, rings[0][i],
                                           rings[0][(i + 1) % n]])
                            for ri in range(len(rings) - 1):
                                for i in range(n):
                                    gp.append([rings[ri][i], rings[ri + 1][i],
                                               rings[ri + 1][(i + 1) % n],
                                               rings[ri][(i + 1) % n]])
                            for i in range(n):
                                gp.append([1, rings[-1][(i + 1) % n],
                                           rings[-1][i]])
                            if matches(gen, gp):
                                params = f"segments={n}, ring_count={rc}, " \
                                         f"radius={fnum(c_z)}"
                                _sx, _sy = a_est / c_z, b_est / c_z
                                if abs(_sx - 1) > 1e-4 or abs(_sy - 1) > 1e-4:
                                    params += f", scale=({fnum(_sx)}, " \
                                              f"{fnum(_sy)}, 1)"
                                    return ("primitive_uv_sphere_add",
                                            params, "UV-Kugel skaliert")
                                return ("primitive_uv_sphere_add",
                                        params, "UV-Kugel")

        # ---- Ico sphere -----------------------------------------------------
        if polys and all(len(p) == 3 for p in polys):
            radii = [_m.hypot(v[0], v[1], v[2]) for v in vs]
            r = radii[0]
            if r > 0 and all(close(x, r, 2e-3) for x in radii):
                subs = {12: 1, 42: 2, 162: 3, 642: 4, 2562: 5}
                if nv in subs:
                    gen_v, gen_p = self._ico_generate(subs[nv], r)
                    if gen_v and matches(gen_v, gen_p):
                        return ("primitive_ico_sphere_add",
                                f"subdivisions={subs[nv]}, radius={fnum(r)}",
                                "Ico-Kugel")

        # ---- Torus ----------------------------------------------------------
        if polys and len(polys) == nv and nv >= 9 and \
                all(len(p) == 4 for p in polys):
            pts = [(_m.hypot(v[0], v[1]), v[2]) for v in vs]
            rho0, zz0 = pts[0]
            partner = None
            for (rho, zz) in pts:
                if abs(rho - rho0) > 1e-3 * max(1.0, rho0):
                    partner = (rho, zz)
                    break
            if partner:
                rho1, zz1 = partner
                R = ((rho0 * rho0 + zz0 * zz0) - (rho1 * rho1 + zz1 * zz1)) \
                    / (2 * (rho0 - rho1))
                cc = (rho0 * rho0 + zz0 * zz0) - 2 * R * rho0
                r = _m.sqrt(max(cc + R * R, 0.0))
                if r > 0 and all(close(_m.hypot(rho - R, zz), r, 2e-3)
                                 for rho, zz in pts):
                    angs = set(round(_m.atan2(v[1], v[0]), 4) for v in vs)
                    mmaj = len(angs)
                    if mmaj >= 3 and nv % mmaj == 0:
                        mmin = nv // mmaj
                        if mmin >= 3:
                            gen = []
                            for i in range(mmaj):
                                u = 2 * _m.pi * i / mmaj
                                for j in range(mmin):
                                    vv = 2 * _m.pi * j / mmin
                                    rr = R + r * _m.cos(vv)
                                    gen.append((rr * _m.cos(u),
                                                rr * _m.sin(u),
                                                r * _m.sin(vv)))
                            gp = []
                            for i in range(mmaj):
                                for j in range(mmin):
                                    aa = i * mmin + j
                                    bb = ((i + 1) % mmaj) * mmin + j
                                    ccc = ((i + 1) % mmaj) * mmin + (j + 1) % mmin
                                    dd = i * mmin + (j + 1) % mmin
                                    gp.append([aa, bb, ccc, dd])
                            if matches(gen, gp):
                                return ("primitive_torus_add",
                                        f"major_radius={fnum(R)}, "
                                        f"minor_radius={fnum(r)}, "
                                        f"major_segments={mmaj}, "
                                        f"minor_segments={mmin}", "Torus")
        return None

    # -- Meshes -------------------------------------------------------------
    def _gen_meshes(self, L):
        if not self.meshes:
            return
        ap = L.append
        _seen_geom = {}
        ap("# --- Meshes ---")
        _mtot = max(1, len(self.meshes))
        for mi, (name, info) in enumerate(self.meshes.items()):
            self._progress(58 + 30 * mi // _mtot, "Generating mesh code")
            mv = f"mesh_{mi}"
            ap(f"# Mesh '{name}': {info['totvert']} vertices, "
               f"{info['totpoly']} faces, {info['totedge']} Edges")
            _full = len(info["verts"] or ()) == info["totvert"]
            _edges = (info.get("edges") if _full else None) or {
                "loose": [], "data": {}}
            _prim = getattr(self, "_prims", {}).get(name)
            if _prim is not None:
                _op, _params, _label = _prim
                ap(f"# Recognized as a primitive ({_label}):")
                ap(f"bpy.ops.mesh.{_op}({_params}, location=(0, 0, 0))")
                ap("_tmp_obj = bpy.context.active_object")
                ap(f"{mv} = _tmp_obj.data")
                ap(f"{mv}.name = {name!r}")
                if not (self.options.get("include_uvs", True)
                        and info.get("uv_layers")):
                    ap(f"for _l in list({mv}.uv_layers): {mv}.uv_layers.remove(_l)")
                ap("bpy.data.objects.remove(_tmp_obj, do_unlink=True)")
                ap("del _tmp_obj")
            elif info["verts"] is None:
                ap(f"{mv} = bpy.data.meshes.new(name={name!r})")
                ap(f"# TRUNCATED: the geometry of '{name}' is not "
                   f"included (vertex budget).")
            else:
                _dup_of = None
                _loose = repr(_edges["loose"])
                try:
                    _mkey = _mesh_geom_key(info)
                    _dup_of = _seen_geom.get(_mkey)
                    if _dup_of is None:
                        _seen_geom[_mkey] = mi
                except Exception:
                    _dup_of = None
                if _dup_of is not None:
                    # Same geometry: the data are already written above, only
                    # make a new, independent mesh from them.
                    ap(f"{mv} = bpy.data.meshes.new(name={name!r})")
                    ap(f"{mv}.from_pydata(_verts_{_dup_of}, {_loose}, "
                       f"_polys_{_dup_of})")
                    ap(f"{mv}.update()")
                else:
                    if self.options.get("kompakt"):
                        _emit_compact_rows(
                            ap, f"_verts_{mi}",
                            (" ".join(fnum(_c) for _c in _v)
                             for _v in info["verts"]),
                            "tuple(map(float, _s.split()))")
                        _emit_compact_rows(
                            ap, f"_polys_{mi}",
                            (" ".join(str(int(_i)) for _i in _p)
                             for _p in (info["polys"] or [])),
                            "[int(_t) for _t in _s.split()]")
                    else:
                        ap(f"_verts_{mi} = [")
                        line = ""
                        for i, v in enumerate(info["verts"]):
                            line += f"({fnum(v[0])},{fnum(v[1])},{fnum(v[2])}),"
                            if (i + 1) % 8 == 0:
                                ap("    " + line)
                                line = ""
                        if line:
                            ap("    " + line)
                        ap("]")
                        ap(f"_polys_{mi} = [")
                        line = ""
                        for i, p in enumerate(info["polys"] or []):
                            line += str(list(p)) + ","
                            if (i + 1) % 8 == 0:
                                ap("    " + line)
                                line = ""
                        if line:
                            ap("    " + line)
                        ap("]")
                    ap(f"{mv} = bpy.data.meshes.new(name={name!r})")
                    if len(_loose) > 100:
                        self._emit_items(ap, f"_edges_{mi} = [",
                                         map(repr, _edges["loose"]), "]")
                        _loose = f"_edges_{mi}"
                    ap(f"{mv}.from_pydata(_verts_{mi}, {_loose}, _polys_{mi})")
                    ap(f"{mv}.update()")
            if info["verts"] is not None:
                # Material index per polygon
                if info.get("material_indices") and any(info["material_indices"]):
                    ap(f"# Material index per face of '{name}':")
                    ap(f"for _p, _mi in zip({mv}.polygons, "
                       f"{info['material_indices']!r}): _p.material_index = _mi")
                sharp = info.get("sharp_face")
                if sharp and not all(sharp):
                    smooth = (f"[True] * {len(sharp)}" if not any(sharp)
                              else "[" + ",".join("0" if v else "1"
                                                  for v in sharp) + "]")
                    ap(f"_smooth = {smooth}")
                    ap(f"if len({mv}.polygons) == len(_smooth):")
                    ap(f"    {mv}.polygons.foreach_set('use_smooth', _smooth)")
                # UV layers
                for uv_name, uv_data in (info.get("uv_layers", [])
                                          if self.options.get("include_uvs", True)
                                          and _prim is None else []):
                    ap(f"_uv = {mv}.uv_layers.new(name={uv_name!r})")
                    if self.options.get("kompakt"):
                        _emit_compact_rows(
                            ap, "_uv_data",
                            (" ".join(fnum(_c) for _c in _uvv)
                             for _uvv in uv_data),
                            "tuple(map(float, _s.split()))")
                    else:
                        ap("_uv_data = [")
                        _line = ""
                        for _ui, _uvv in enumerate(uv_data):
                            _line += f"({fnum(_uvv[0])},{fnum(_uvv[1])}),"
                            if (_ui + 1) % 8 == 0:
                                ap("    " + _line)
                                _line = ""
                        if _line:
                            ap("    " + _line)
                        ap("]")
                    ap("for _loop, _uvv in zip(_uv.data, _uv_data): "
                       "_loop.uv = _uvv")
                    ap("del _uv_data")
                # Additional data only with complete geometry
                for _an, _vals in _edges["data"].items():
                    if _an.startswith("use_"):
                        self._emit_items(
                            ap, f"_edge_data({mv}, {_an!r}, dict.fromkeys([",
                            map(repr, _vals), "], True))")
                    else:
                        self._emit_items(
                            ap, f"_edge_data({mv}, {_an!r}, {{",
                            (f"{k!r}: {prop_repr(v) if not isinstance(v, tuple) else vec_repr(v)}"
                             for k, v in _vals.items()), "})")
                for _dom, _an, _kind, _vals in (
                        info.get("attributes", []) if _full else []):
                    self._emit_items(
                        ap, f"_attribute({mv}, {_an!r}, {_kind!r}, {_dom!r}, [",
                        (fnum(v) if isinstance(v, float) else str(int(v))
                         for v in _vals) if any(_vals) else (), "])")
                # Color attributes
                _poly_full = len(info.get("polys") or []) == info["totpoly"]
                for _ca in info.get("color_attributes", []):
                    _dom = _ca["domain"]
                    _ok = ((_dom == "POINT" and _full)
                           or (_dom == "CORNER" and _full and _poly_full)
                           or (_dom == "FACE" and _poly_full))
                    if not _ok:
                        continue
                    _bt = ('FLOAT_COLOR' if _ca.get("bpp") == "f"
                           else 'BYTE_COLOR')
                    ap(f"# Color attribute '{_ca['name']}' ({_bt}, {_dom})")
                    ap("try:")
                    ap(f"    _ca = {mv}.color_attributes.new("
                       f"        name={_ca['name']!r}, type={_bt!r}, domain={_dom!r})")
                    ap("    _ca_flat = []")
                    _flat = [c for rgba in _ca["data"] for c in rgba]
                    for _s0 in range(0, len(_flat), 32):
                        ap(f"    _ca_flat += {_flat[_s0:_s0 + 32]!r}")
                    ap("    _ca.data.foreach_set('color', _ca_flat)")
                    ap("    del _ca_flat")
                    ap("except Exception:")
                    ap("    pass")
                active = [(k, v) for k, v in info.get("active", {}).items()
                          if len(info["uv_layers" if k.endswith("uv")
                                      else "color_attributes"]) > 1]
                if active:
                    ap(f"_layers({mv}, " + ", ".join(
                        f"{k}={v!r}" for k, v in active) + ")")

            # Material slots
            for slot_name in info.get("materials", []):
                if slot_name:
                    ap(f"{mv}.materials.append(bpy.data.materials[{slot_name!r}])")
                else:
                    ap(f"{mv}.materials.append(None)")
            if info.get("fake_user"):
                ap(f"{mv}.use_fake_user = True")
            self._emit_set(ap, mv, info["fields"], f"Mesh '{info['name']}'")
            self._emit_idprops(ap, mv, info.get("idprops"))
            ap("")

    # -- Curves ---------------------------------------------------------------
    def _gen_curves(self, L):
        if not self.curves:
            return
        ap = L.append
        ap("# --- Curves and text objects ---")
        for ci, (name, info) in enumerate(self.curves.items()):
            cv = f"curve_{ci}"
            bpy_type = info["bpy_type"] if info["bpy_type"] in ("CURVE", "SURFACE", "FONT") else "CURVE"
            ap(f"{cv} = bpy.data.curves.new(name={name!r}, type={bpy_type!r})")
            if bpy_type == "FONT" and info.get("body"):
                ap(f"{cv}.body = {info['body']!r}")
            if info.get("boxes", [(0.0,) * 4]) != [(0.0,) * 4]:
                ap(f"_text_boxes({cv}, ["
                   + ", ".join(vec_repr(b, 4) for b in info["boxes"]) + "])")
            self._emit_set(ap, cv, info["fields"], f"Curve '{name}'")
            self._emit_profile(ap, f"{cv}.bevel_profile", info.get("profile"))
            self._emit_block(ap, cv, info)
            self._emit_slots(ap, cv, info.get("materials"))
            if info.get("format"):
                self._emit_items(ap, f"_text_format({cv}, [", (
                    f"({a}, {b}, {styles!r}, {mat}, {fnum(kern)})"
                    for a, b, styles, mat, kern in info["format"]), "])")
            # Splines
            for sp in info.get("splines", []) if bpy_type != "FONT" else []:
                stype = SPLINE_TYPE_MAP.get(sp["type_int"], "POLY")
                grid = bpy_type == "SURFACE" and sp["pntsv"] > 1
                if grid:
                    ap(f"_sp = _grid({cv}, {sp['pntsu']}, {sp['pntsv']})")
                else:
                    ap(f"_sp = {cv}.splines.new(type={stype!r})")
                pts = sp.get("points", [])
                if sp.get("kind") == "BEZIER" and pts:
                    ap(f"_sp.bezier_points.add({len(pts) - 1})")
                    for pi, p in enumerate(pts):
                        ap(f"_bp = _sp.bezier_points[{pi}]")
                        ap(f"_bp.co = {vec_repr(p['co'], 3)}")
                        ap(f"_bp.handle_left = {vec_repr(p['hl'], 3)}")
                        ap(f"_bp.handle_right = {vec_repr(p['hr'], 3)}")
                        h1 = HANDLE_MAP.get(p.get("h1"))
                        h2 = HANDLE_MAP.get(p.get("h2"))
                        if h1:
                            ap(f"_bp.handle_left_type = {h1!r}")
                        if h2:
                            ap(f"_bp.handle_right_type = {h2!r}")
                        if p.get("radius") not in (None, 1, 1.0):
                            ap(f"_bp.radius = {fnum(p['radius'])}")
                        if p.get("tilt"):
                            ap(f"_bp.tilt = {fnum(p['tilt'])}")
                elif pts:
                    if not grid:
                        ap(f"_sp.points.add({len(pts) - 1})")
                    for pi, p in enumerate(pts):
                        co = p["co"]
                        co4 = tuple(co[:3]) + (float(co[3]) if len(co) > 3 else 1.0,)
                        ap(f"_sp.points[{pi}].co = {vec_repr(co4, 4)}")
                        if p.get("radius") not in (None, 1, 1.0):
                            ap(f"_sp.points[{pi}].radius = {fnum(p['radius'])}")
                        if p.get("tilt"):
                            ap(f"_sp.points[{pi}].tilt = {fnum(p['tilt'])}")
                if sp["mat_nr"]:
                    ap(f"_sp.material_index = {sp['mat_nr']}")
                # after the points: the order is limited by their number
                self._emit_set(ap, "_sp", sp["fields"], f"Curve '{name}'")
            self._emit_idprops(ap, cv, info.get("idprops"))
            ap("")

    # -- Lights and cameras (own method: also needed without curves) ----------
    def _gen_lamps_cameras(self, L):
        if not self.lamps and not self.cameras:
            return
        ap = L.append
        ap("# --- Lights and cameras ---")
        for li, (name, info) in enumerate(self.lamps.items()):
            lv = f"lamp_{li}"
            lt = LAMP_TYPE_MAP.get(info["type_int"], "POINT")
            ap(f"{lv} = bpy.data.lights.new(name={name!r}, type={lt!r})")
            self._emit_set(ap, lv, info["fields"], f"Light '{name}'")
            self._emit_block(ap, lv, info)
            if info["nodetree"].get("nodes"):
                self._gen_node_tree(L, info["nodetree"], f"nt_l{li}", f"l{li}", lv)
            self._emit_idprops(ap, lv, info.get("idprops"))
            ap("")
        for ci2, (name, info) in enumerate(self.cameras.items()):
            cv2 = f"camera_{ci2}"
            ap(f"{cv2} = bpy.data.cameras.new(name={name!r})")
            p = info.get("props", {})
            if "type" in p:
                ct = CAMERA_TYPE_MAP.get(int(p["type"]))
                if ct:
                    ap(f"{cv2}.type = {ct!r}")
            self._emit_set(ap, cv2, info["fields"], f"Camera '{name}'")
            self._emit_block(ap, cv2, info)
            self._emit_idprops(ap, cv2, info.get("idprops"))
            ap("")

    @staticmethod
    def _emit_slots(ap, var, names):
        for name in names or ():
            ap(f"{var}.materials.append("
               + (f"bpy.data.materials[{name!r}]" if name else "None") + ")")

    # -- Lattice / Meta / PointCloud / Volume / Speaker -----------------------
    def _gen_simple_data(self, L):
        if not self.simple_data:
            return
        ap = L.append
        ap("# --- Other data (lattices, metaballs, points, volumes, speakers) ---")
        counters = {}
        for (cat, name), info in self.simple_data.items():
            counters[cat] = counters.get(cat, 0) + 1
            var = f"data_{cat.lower()}_{counters[cat]-1}"
            info["_var"] = var
            what = f"{cat.replace('_', ' ').capitalize()} '{name}'"
            coll = {"LATTICE": "lattices", "META": "metaballs",
                    "POINTCLOUD": "pointclouds", "VOLUME": "volumes",
                    "SPEAKER": "speakers", "CURVES": "hair_curves",
                    "LIGHT_PROBE": "lightprobes"}.get(cat)
            if coll:
                kind = f", {info['type']!r}" if "type" in info else ""
                ap(f"{var} = bpy.data.{coll}.new({name!r}{kind})")
                if cat == "LATTICE":
                    ap("{0}.points_u, {0}.points_v, {0}.points_w = {1}".format(
                        var, ", ".join(map(str, info["size"]))))
                if cat == "POINTCLOUD" and info["positions"]:
                    ap(f"_points({var}, {len(info['positions'])})")
                self._emit_set(ap, var, info["fields"], what)
                self._emit_block(ap, var, info)
                self._emit_slots(ap, var, info["materials"])
                self._emit_idprops(ap, var, info["idprops"])
            if cat == "LATTICE":
                self._emit_items(
                    ap, f"{var}.points.foreach_set('co_deform', [",
                    (fnum(c) for p in info["points"] for c in p), "])")
            elif cat == "META":
                for el in info["elements"]:
                    self._emit_set(ap, f"{var}.elements.new()", el, what)
            elif cat in ("POINTCLOUD", "CURVES"):
                if cat == "CURVES":
                    self._emit_items(ap, f"{var}.add_curves([",
                                     map(str, info["sizes"]), "])")
                for dom, an, kind, vals in [(
                        "POINT", "position", "FLOAT_VECTOR",
                        [c for p in info["positions"] for c in p])] \
                        + info["attributes"]:
                    self._emit_items(
                        ap, f"_attribute({var}, {an!r}, {kind!r}, {dom!r}, [",
                        (fnum(v) if isinstance(v, float) else str(int(v))
                         for v in vals) if any(vals) else (), "])")
            elif not coll:
                ap(f"# Data '{name}' of type '{cat}' "
                   f"(raw values: {_dict_comment(info.get('props', {}))})")
                ap(f"{var} = None  # {cat}: not created")
            ap("")

    # -- Armature data (bones follow later in edit mode) ----------------------
    def _gen_armatures_data(self, L):
        if not self.armatures:
            return
        ap = L.append
        ap("# --- Armatures (bones: see below) ---")
        for ai, (name, info) in enumerate(self.armatures.items()):
            var = f"armdata_{ai}"
            ap(f"{var} = bpy.data.armatures.new(name={name!r})")
            self._emit_set(ap, var, info["fields"], f"Armature '{name}'")
            self._emit_block(ap, var, info)
            self._emit_idprops(ap, var, info["idprops"])
            ap("")

    # -- Collections ----------------------------------------------------------
    def _gen_collections_create(self, L):
        if not self.collections:
            return
        ap = L.append
        ap("# --- Collections ---")
        for ci, name in enumerate(self.collections.keys()):
            var = f"col_{ci}"
            self._col_vars[name] = var
            ap(f"{var} = bpy.data.collections.new(name={name!r})")
            self._emit_set(ap, var, self.collections[name]["fields"],
                           f"Collection '{name}'")
            self._emit_idprops(ap, var, self.collections[name]["idprops"])
        # Hierarchy
        child_set = set()
        for cname, cinfo in self.collections.items():
            if cname not in self._col_vars:
                continue
            for child in cinfo["children"]:
                if child in self._col_vars:
                    ap(f"{self._col_vars[cname]}.children.link({self._col_vars[child]})")
                    child_set.add(child)
        in_scene = set()
        for si, sc in enumerate(self.scenes_info):
            for cname in sc["root"][1]:
                if cname in self._col_vars:
                    in_scene.add(cname)
                    ap(f"scene_{si}.collection.children.link({self._col_vars[cname]})")
        for cname, var in self._col_vars.items():
            if cname not in child_set | in_scene:
                # e.g. only used by collection instances
                ap(f"{var}.use_fake_user = True")
        ap("")

    # -- Objects --------------------------------------------------------------
    def _data_var_for(self, info):
        name = info.get("data_name")
        cls = info.get("data_class")
        if name is None:
            return "None"
        if cls == "Image":
            return f"bpy.data.images.get({name!r})"
        if cls == "Mesh" and name in self.meshes:
            return f"mesh_{list(self.meshes.keys()).index(name)}"
        if cls == "Curve" and name in self.curves:
            return f"curve_{list(self.curves.keys()).index(name)}"
        if cls == "Lamp" and name in self.lamps:
            return f"lamp_{list(self.lamps.keys()).index(name)}"
        if cls == "Camera" and name in self.cameras:
            return f"camera_{list(self.cameras.keys()).index(name)}"
        if cls in ("bArmature", "Armature") and name in self.armatures:
            return f"armdata_{list(self.armatures.keys()).index(name)}"
        if cls in ("GreasePencil", "bGPdata") and name in self.gp_data:
            return f"gp_{list(self.gp_data.keys()).index(name)}"
        catmap = {"Lattice": "LATTICE", "MetaBall": "META",
                  "PointCloud": "POINTCLOUD", "Volume": "VOLUME",
                  "Speaker": "SPEAKER", "LightProbe": "LIGHT_PROBE",
                  "Curves": "CURVES"}
        if cls in catmap:
            inf = self.simple_data.get((catmap[cls], name))
            if inf and inf.get("_var"):
                return inf["_var"]
        return "None"

    def _gen_grease_pencils(self, L):
        if not self.gp_data:
            return
        ap = L.append
        ap("# --- Grease Pencil ---")
        for gi, (name, info) in enumerate(self.gp_data.items()):
            gv = f"gp_{gi}"
            ap(f"{gv} = bpy.data.grease_pencils.new(name={name!r})")
            for _mi, _mn in enumerate(info.get("materials", [])):
                if _mn:
                    ap(f"if {_mn!r} in bpy.data.materials: "
                       f"{gv}.materials.append(bpy.data.materials[{_mn!r}])")
                else:
                    ap(f"{gv}.materials.append(bpy.data.materials.new(name=''))")
            if info.get("version") == 3:
                for li, layer in enumerate(info.get("layers", [])):
                    lv = f"_gpl_{gi}_{li}"
                    ap(f"{lv} = {gv}.layers.new({layer['name']!r})")
                    for fi, (_fno, _didx) in enumerate(layer.get("frames", [])):
                        _drawings = info.get("drawings", [])
                        if _didx < 0 or _didx >= len(_drawings):
                            continue
                        _drw = _drawings[_didx]
                        if not _drw.get("strokes"):
                            continue
                        fv = f"_gpf_{gi}_{li}_{fi}"
                        dv = f"_gpd_{gi}_{li}_{fi}"
                        ap(f"{fv} = {lv}.frames.new({int(_fno)})")
                        ap(f"{dv} = {fv}.drawing")
                        ap("try:")
                        ap(f"    {dv}.add_strokes({list(_drw['strokes'])!r})")
                        _flat = [c for _p in _drw.get("points", [])
                                 for c in _p]
                        ap(f"    _pos = {_flat!r}")
                        ap(f"    {dv}.attributes['position'].data.foreach_set('vector', _pos)")
                        _mi = _drw.get("material_index")
                        if _mi and any(int(v) for v in _mi):
                            ap(f"    if 'material_index' in {dv}.attributes:")
                            ap(f"        {dv}.attributes['material_index'].data.foreach_set('value', {list(_mi)!r})")
                        ap("except Exception: pass")
            else:
                for li, layer in enumerate(info.get("layers", [])):
                    lv = f"_gpl_{gi}_{li}"
                    ap(f"{lv} = {gv}.layers.new({layer['name']!r})")
                    for _fr in layer.get("frames_v2", []):
                        ap("try:")
                        ap(f"    _fr = {lv}.frames.new({int(_fr['frame'])})")
                        for _st in _fr.get("strokes", []):
                            _pts = _st.get("points", [])
                            if not _pts:
                                continue
                            ap("    _st = _fr.strokes.new()")
                            ap(f"    _st.points.add({len(_pts)})")
                            for _pi, _p in enumerate(_pts):
                                ap(f"    _st.points[{_pi}].co = {vec_repr(_p, 3)}")
                                _prs = _st.get("pressure", [])
                                if _pi < len(_prs) and abs(_prs[_pi] - 1.0) > 1e-6:
                                    ap(f"    _st.points[{_pi}].pressure = {fnum(_prs[_pi])}")
                            if _st.get("mat_nr"):
                                ap(f"    _st.material_index = {int(_st['mat_nr'])}")
                        ap("except Exception: pass")
            ap("")

    @staticmethod
    def _by_weight(names, weights):
        """One dict {weight: [points]} per vertex group."""
        out = [{} for _ in names]
        for i, groups in enumerate(weights):
            for nr, weight in groups:
                if nr < len(out):
                    out[nr].setdefault(weight, []).append(i)
        return out

    def _gen_objects(self, L):
        ap = L.append
        ap("# --- Objects ---")
        roots = {}
        for si, sc in enumerate(self.scenes_info):
            for oname in sc["root"][0]:
                roots.setdefault(oname, []).append(si)
        _mesh_extras_done = set()
        _mesh_vgroup_sig = {}
        for oi, info in enumerate(self.objects_info):
            ov = f"obj_{oi}"
            self._obj_vars[info["name"]] = ov
            # Vertex groups of this object: since Blender 4.0 they belong to
            # the mesh (shared), in older files to each object. If they differ
            # from the first user of the mesh, this object gets a copy of the
            # mesh, so that it does not inherit foreign groups.
            _minfo0 = self.meshes.get(info.get("data_name") or "")
            _dname0 = info.get("data_name") or ""
            _desired0 = info.get("vgroup_names")
            if _desired0 is None and _minfo0:
                _desired0 = _minfo0.get("vertex_groups") or []
            _sig0 = tuple(_desired0 or [])
            _can_groups = bool(_minfo0 and info.get("data_class") == "Mesh"
                               and _minfo0.get("verts")
                               and len(_minfo0["verts"]) == _minfo0.get("totvert"))
            _dvar = self._data_var_for(info)
            _clone_var = None
            if (_can_groups and _dname0 in _mesh_vgroup_sig
                    and _mesh_vgroup_sig[_dname0] != _sig0 and _dvar != "None"):
                _clone_var = f"{ov}_mesh"
                ap(f"{_clone_var} = {_dvar}.copy()")
            if _dname0 and _dname0 not in _mesh_vgroup_sig:
                _mesh_vgroup_sig[_dname0] = _sig0
            # An empty for unknown data types, so that the rest works
            ap(f"{ov} = bpy.data.objects.new(name={info['name']!r}, "
               f"object_data={_clone_var or _dvar})")
            for si in roots.get(info["name"], []):
                ap(f"scene_{si}.collection.objects.link({ov})")
            for cname in info.get("collections", []):
                if cname in self._col_vars:
                    ap(f"{self._col_vars[cname]}.objects.link({ov})")
            ap(f"{ov}.location = {vec_repr(info['loc'], 3)}")
            if info["rotmode"] == 0:
                ap(f"{ov}.rotation_mode = 'QUATERNION'")
                ap(f"{ov}.rotation_quaternion = {vec_repr(info['quat'], 4)}")
            elif info["rotmode"] == -1:
                ap(f"{ov}.rotation_mode = 'AXIS_ANGLE'")
                ap(f"{ov}.rotation_axis_angle = "
                   f"({fnum(info['rot_angle'])}, {fnum(info['rot_axis'][0])}, "
                   f"{fnum(info['rot_axis'][1])}, {fnum(info['rot_axis'][2])})")
            else:
                _orm = {2: "XZY", 3: "YXZ", 4: "YZX",
                        5: "ZXY", 6: "ZYX"}.get(info["rotmode"])
                if _orm:
                    ap(f"{ov}.rotation_mode = {_orm!r}")
                ap(f"{ov}.rotation_euler = {vec_repr(info['rot'], 3)}")
            ap(f"{ov}.scale = {vec_repr(info['scale'], 3)}")
            if any(abs(x) > 1e-9 for x in info.get("dloc", ())):
                ap(f"{ov}.delta_location = {vec_repr(info['dloc'], 3)}")
            if any(abs(x) > 1e-9 for x in info.get("drot", ())):
                ap(f"{ov}.delta_rotation_euler = {vec_repr(info['drot'], 3)}")
            if any(abs(x - 1.0) > 1e-9 for x in info.get("dsize", ())):
                ap(f"{ov}.delta_scale = {vec_repr(info['dsize'], 3)}")
            if info.get("hide_viewport"):
                ap(f"{ov}.hide_viewport = {bool(int_val(info['hide_viewport']))}")
            if info.get("hide_render"):
                ap(f"{ov}.hide_render = {bool(int_val(info['hide_render']))}")
            fields = info["fields"]
            if info.get("data_name"):  # settings of empties
                fields = [f for f in fields if not f[0].startswith("empty_")]
            self._emit_set(ap, ov, fields, f"Object '{info['name']}'")
            # Vertex groups (belong to the object, not to the mesh)
            _minfo = self.meshes.get(info.get("data_name") or "")
            _dname = info.get("data_name") or ""
            _first_mesh_use = _dname not in _mesh_extras_done
            _mesh_extras_done.add(_dname)
            if _can_groups and (_first_mesh_use or _clone_var is not None):
                if _clone_var is not None:
                    ap(f"{ov}.vertex_groups.clear()")
                if _desired0:
                    ap(f"# Vertex groups of '{info['name']}':")
                for _gi, _gn in enumerate(_desired0):
                    _gname = _gn if _gn else "Group" + str(_gi)
                    ap(f"{ov}.vertex_groups.new(name={_gname!r})")
                _weights = _minfo.get("vgroup_weights") or []
                for _gi, _by_w in enumerate(self._by_weight(
                        _desired0, _weights)):
                    _gname = _desired0[_gi] or "Group" + str(_gi)
                    for _w, _idxs in _by_w.items():
                        for _s0 in range(0, len(_idxs), 400):
                            ap(f"{ov}.vertex_groups[{_gname!r}].add("
                               f"{_idxs[_s0:_s0 + 400]!r}, {fnum(_w)}, 'REPLACE')")
            # Shape keys (belong to the object; basis = current mesh
            # coordinates)
            if (_first_mesh_use and _minfo and info.get("data_class") == "Mesh"
                    and _minfo.get("verts")
                    and len(_minfo["verts"]) == _minfo["totvert"]
                    and _minfo.get("shape_keys")):
                ap(f"# Shape keys of '{info['name']}':")
                ap(f"{ov}.shape_key_add(name={_minfo['shape_keys'][0]['basis']!r}, from_mix=False)")
                for _sk in _minfo["shape_keys"]:
                    ap(f"_kb = {ov}.shape_key_add("
                       f"name={_sk['name']!r}, from_mix=False)")
                    for _idx, _co in _sk["points"]:
                        ap(f"_kb.data[{_idx}].co = {vec_repr(_co, 3)}")
                    if (_sk.get("slider_min") is not None
                            and _sk.get("slider_max") is not None
                            and (_sk["slider_min"], _sk["slider_max"]) != (0.0, 1.0)):
                        ap(f"_kb.slider_min = {fnum(_sk['slider_min'])}")
                        ap(f"_kb.slider_max = {fnum(_sk['slider_max'])}")
                    if _sk.get("value") is not None:
                        ap(f"_kb.value = {fnum(_sk['value'])}")
                    if _sk["mute"]:
                        ap("_kb.mute = True")
                    if _sk["vgroup"]:
                        ap(f"_kb.vertex_group = {_sk['vgroup']!r}")
                    if _sk["relative"]:
                        ap(f"_kb.relative_key = {ov}.data.shape_keys"
                           f".key_blocks.get({_sk['relative']!r})")
            shared = self.curves if info.get("data_class") == "Curve" else {
                n: i for (c, n), i in self.simple_data.items()
                if c == "LATTICE" and info.get("data_class") == "Lattice"}
            extra = shared.get(_dname) or {}
            for _gn, _members in zip(
                    extra.get("vertex_groups", ()),
                    self._by_weight(extra.get("vertex_groups", ()),
                                    extra.get("vgroup_weights", ()))):
                if _first_mesh_use:
                    ap(f"_group = {ov}.vertex_groups.new(name={_gn!r})")
                    for _w, _idxs in _members.items():
                        ap(f"_group.add({_idxs!r}, {fnum(_w)}, 'REPLACE')")
            if extra.get("keys") and _first_mesh_use:
                keys = extra["keys"]
                self._emit_items(ap, f"_shape_keys({ov}, [", (
                    f"({n!r}, {{{', '.join(f'{k!r}: {self._value_code(v)}' for k, v in props)}}}, "
                    f"{base!r}, [{', '.join(vec_repr(p) for p in points)}])"
                    for n, props, base, points in keys["keys"]),
                    "])" if keys["relative"] else
                    f"], False, {fnum(keys['eval_time'] or 0.0)})")
                self._animated.append((f"{ov}.data.shape_keys", keys["anim"]))
            # Material slots of the object (if different from the mesh)
            for _si, _mn in info.get("material_links", []):
                ap(f"if len({ov}.material_slots) > {_si}:")
                ap(f"    {ov}.material_slots[{_si}].link = 'OBJECT'")
                ap(f"    {ov}.material_slots[{_si}].material = "
                   + (f"bpy.data.materials.get({_mn!r})" if _mn else "None"))
            if info["active_material"] > 1:
                ap(f"{ov}.active_material_index = {info['active_material'] - 1}")
            if info["field"] is not None:
                self._emit_fields_call(ap, f"_field({ov}, ", info["field"],
                                       f"Force field of '{info['name']}'")
            self._emit_idprops(ap, ov, info.get("idprops"))
            ap("")
        # Parenting last (all parents exist now)
        ap("# --- Parenting ---")
        for info in self.objects_info:
            if info.get("parent_name") and info["parent_name"] in self._obj_vars:
                ov = self._obj_vars[info["name"]]
                ap(f"{ov}.parent = {self._obj_vars[info['parent_name']]}")
                ptype = info.get("parent_type")
                if ptype == 4:
                    ap(f"_set({ov}, {{'parent_type': ['ARMATURE', 'LATTICE']}})")
                elif ptype in (5, 6):
                    ap(f"{ov}.parent_type = "
                       + ("'VERTEX'" if ptype == 5 else "'VERTEX_3'"))
                    ap(f"{ov}.parent_vertices = {info['parent_vertices']!r}")
                elif ptype == 7:
                    # the bone first, or Blender reports an unknown bone
                    ap(f"{ov}.parent_bone = {info['parent_bone']!r}")
                    ap(f"{ov}.parent_type = 'BONE'")
                pinv = info.get("parentinv") or ()
                if len(pinv) == 16 and not all(
                        abs(pinv[i * 4 + j] - (1.0 if i == j else 0.0)) < 1e-9
                        for i in range(4) for j in range(4)):
                    self._emit_matrix(ap, f"{ov}.matrix_parent_inverse", pinv)
        ap("")

    # -- Armature bones -------------------------------------------------------
    def _gen_armature_bones(self, L):
        # Find the object variables of the armatures
        targets = []
        for info in self.objects_info:
            if info.get("data_class") in ("bArmature", "Armature") \
                    and info.get("data_name") in self.armatures:
                targets.append(info)
        if not targets:
            return
        ap = L.append
        ap("# --- Bones ---")
        for info in targets:
            ov = self._obj_vars.get(info["name"])
            arm = self.armatures[info["data_name"]]
            if not ov or not arm.get("bones"):
                continue
            ap(f"_state = _begin({ov})")
            ap("bpy.ops.object.mode_set(mode='EDIT')")
            ap(f"_arm = {ov}.data")
            for bi, bone in enumerate(arm["bones"]):
                ap(f"_eb = _arm.edit_bones.new({bone['name']!r})")
                ap(f"_eb.head = {vec_repr(bone['head'], 3)}")
                ap(f"_eb.tail = {vec_repr(bone['tail'], 3)}")
                if bone.get("roll"):
                    ap(f"_eb.roll = {fnum(bone['roll'])}")
                elif bone.get("z_axis"):
                    ap(f"_eb.align_roll({vec_repr(bone['z_axis'], 3)})")
                if bone.get("parent"):
                    ap(f"_eb.parent = _arm.edit_bones[{bone['parent']!r}]")
                    if bone.get("flag", 0) & 16:
                        ap("_eb.use_connect = True")
            ap("bpy.ops.object.mode_set(mode='OBJECT')")
            for bone in arm["bones"]:
                var = f"_arm.bones[{bone['name']!r}]"
                handles = [f for f in bone["fields"]
                           if f[0].startswith("bbone_custom_handle_")]
                self._emit_set(ap, var, [
                    f for f in bone["fields"] if f not in handles],
                    f"Bone '{bone['name']}'")
                for prop, target in handles:
                    self._late.append(f"_set({ov}.data.bones[{bone['name']!r}], "
                                      f"{{{prop!r}: {ov}.data.bones[{target!r}]}})")
                self._emit_idprops(ap, var, bone["idprops"])
            if arm["collections"]:
                self._emit_items(ap, "_bcolls = _bone_collections(_arm, [", (
                    f"({name!r}, {parent}, {visible}, {solo}, {bones!r})"
                    for name, parent, visible, solo, bones, _p
                    in arm["collections"]), "])")
                for i, item in enumerate(arm["collections"]):
                    self._emit_idprops(ap, f"_bcolls[{i}]", item[5])
            _pose = info.get("pose") or {}
            for _bn, _pd in _pose.items():
                _loc = _pd.get("loc") or (0, 0, 0)
                _eul = _pd.get("eul") or (0, 0, 0)
                _quat = _pd.get("quat") or (1, 0, 0, 0)
                _size = _pd.get("size") or (1, 1, 1)
                _rmode = _pd.get("rotmode", 0)
                _ident = (all(abs(_v) < 1e-9 for _v in _loc)
                          and all(abs(_v) < 1e-9 for _v in _eul)
                          and abs(_quat[0] - 1.0) < 1e-6
                          and all(abs(_v) < 1e-6 for _v in _quat[1:])
                          and all(abs(_v - 1.0) < 1e-9 for _v in _size))
                _pbv = f"{ov}.pose.bones[{_bn!r}]"
                if not _ident or _rmode:
                    ap(f"{_pbv}.location = {vec_repr(_loc, 3)}")
                    if _rmode == 0:
                        ap(f"{_pbv}.rotation_mode = 'QUATERNION'")
                        ap(f"{_pbv}.rotation_quaternion = {vec_repr(_quat, 4)}")
                    elif _rmode == -1:
                        _ra = _pd.get("rotaxis") or (0, 0, 1)
                        ap(f"{_pbv}.rotation_mode = 'AXIS_ANGLE'")
                        ap(f"{_pbv}.rotation_axis_angle = ({fnum(_pd.get('rotangle', 0.0))}, {fnum(_ra[0])}, {fnum(_ra[1])}, {fnum(_ra[2])})")
                    else:
                        _emn = {1: "XYZ", 2: "XZY", 3: "YXZ", 4: "YZX",
                                5: "ZXY", 6: "ZYX"}.get(_rmode, "XYZ")
                        ap(f"{_pbv}.rotation_mode = {_emn!r}")
                        ap(f"{_pbv}.rotation_euler = {vec_repr(_eul, 3)}")
                    ap(f"{_pbv}.scale = {vec_repr(_size, 3)}")
                self._emit_set(ap, _pbv, _pd["fields"], f"Bone '{_bn}'")
                if _pd["hide"]:
                    ap(f"_hide_bone({_pbv})")
                if _pd["custom_transform"]:
                    ap(f"{_pbv}.custom_shape_transform = "
                       f"{ov}.pose.bones[{_pd['custom_transform']!r}]")
                self._emit_idprops(ap, _pbv, _pd.get("props"))
                for _con in _pd.get("constraints") or []:
                    self._emit_constraint(ap, _pbv, f"{ov}_bcon", _con)
            ap(f"_end({ov}, _state)")
            ap("")

    # -- Modifiers and constraints --------------------------------------------
    def _gen_rigid_bodies(self, L):
        _rw = getattr(self, "rigid_world", None)
        _robjs = [i for i in self.objects_info if i.get("rigid")]
        if _rw is None and not _robjs:
            return
        ap = L.append
        ap("# --- Rigid bodies ---")

        def _rbw_expr():
            return ("getattr(bpy.context.scene, 'rigidbody_world', None) "
                    "or getattr(bpy.context.scene, 'rigid_body_world', None)")

        ap(f"_rbw = {_rbw_expr()}")
        ap("if _rbw is None:")
        ap("    try: bpy.ops.rigidbody.world_add()")
        ap("    except Exception: pass")
        ap(f"    _rbw = {_rbw_expr()}")
        ap("_rbc0 = (bpy.data.collections.get('Rigid Body World')")
        ap("         or bpy.data.collections.get('RigidBodyWorld'))")
        ap("if _rbw and _rbc0:")
        ap("    try:")
        ap("        _dup = _rbw.collection")
        ap("        if _dup and _dup != _rbc0:")
        ap("            _rbw.collection = _rbc0")
        ap("            bpy.data.collections.remove(_dup)")
        ap("        elif not _dup:")
        ap("            _rbw.collection = _rbc0")
        ap("    except Exception: pass")
        if _rw:
            _fl = int_val(_rw.get("flag"))
            ap("if _rbw:")
            ap(f"    _rbw.enabled = {not (_fl & 1)}")
            if _rw.get("time_scale") is not None:
                ap(f"    if hasattr(_rbw, 'time_scale'): _rbw.time_scale = {fnum(_rw['time_scale'])}")
            if _rw.get("steps_per_second") is not None:
                ap(f"    if hasattr(_rbw, 'substeps_per_frame'): _rbw.substeps_per_frame = {int_val(_rw['steps_per_second'])}")
            if _rw.get("num_solver_iterations") is not None:
                ap(f"    if hasattr(_rbw, 'solver_iterations'): _rbw.solver_iterations = {int_val(_rw['num_solver_iterations'])}")
            if _rw.get("gravity") is not None:
                ap(f"    if hasattr(_rbw, 'gravity'): _rbw.gravity = {vec_repr(tuple(_rw['gravity']), 3)}")
        if _robjs:
            ap("for _o in bpy.data.objects: _o.select_set(False)")
            for info in _robjs:
                ov = self._obj_vars.get(info["name"])
                if not ov:
                    continue
                _r = info["rigid"] or {}
                _typ = "PASSIVE" if int_val(_r.get("type")) == 1 else "ACTIVE"
                ap(f"_state = _begin({ov})")
                ap("try:")
                ap(f"    bpy.ops.rigidbody.object_add(type={_typ!r})")
                ap("except Exception as _e:")
                ap(f"    print('Not created: rigid body', {info['name']!r}, _e)")
                ap(f"_end({ov}, _state)")
                ap(f"_rb = {ov}.rigid_body")
                ap("if _rb:")
                _fl = int_val(_r.get("flag"))
                ap(f"    _rb.enabled = {not (_fl & 32)}")
                ap(f"    if hasattr(_rb, 'kinematic'): _rb.kinematic = {bool(_fl & 1)}")
                _shape = RB_SHAPE_MAP.get(int_val(_r.get("shape"), -1))
                if _shape:
                    ap(f"    _rb.collision_shape = {_shape!r}")
                for _df, _ra in (("mass", "mass"), ("friction", "friction"),
                                 ("restitution", "restitution"),
                                 ("lin_damping", "linear_damping"),
                                 ("ang_damping", "angular_damping"),
                                 ("margin", "collision_margin"),
                                 ("lin_sleep_thresh", "linear_sleeping_threshold"),
                                 ("ang_sleep_thresh", "angular_sleeping_threshold")):
                    _sv = _r.get(_df)
                    if isinstance(_sv, (int, float)) and not isinstance(_sv, bool):
                        ap(f"    if hasattr(_rb, {_ra!r}): _rb.{_ra} = {fnum(_sv)}")
        ap("")

    def _emit_curve_map(self, ap, owner, curves, props, attr=None):
        code = ", ".join("[" + ", ".join(
            f"({fnum(x)}, {fnum(y)}, {h!r})" for x, y, h in c) + "]"
            for c in curves if c)
        if not code:
            return
        tail = f", attr={attr!r}" if attr else ""
        if props:
            tail = ", {" + ", ".join(
                f"{k!r}: {self._value_code(v)}" for k, v in props.items()
            ) + "}" + tail
        ap(f"_curves({owner}, [{code}]{tail})")

    def _emit_curve_maps(self, ap, owner, maps):
        for attr, curves, props in maps or ():
            *path, last = attr.split(".")
            self._emit_curve_map(ap, ".".join([owner, *path]), curves, props,
                                 last)

    def _emit_profile(self, ap, owner, points):
        if len(points or ()) > 1:
            ap(f"_profile({owner}, [" + ", ".join(
                f"({fnum(x)}, {fnum(y)}, {a!r}, {b!r})"
                for x, y, a, b in points) + "])")

    def _emit_constraint(self, ap, owner, var, con):
        what = f"Constraint '{con['name']}'"
        if not con.get("bpy_type"):
            self.warn(f"{what} ({con['class']}) is not exported.")
            return
        ap(f"{var} = _new({owner}.constraints, {con['bpy_type']!r})")
        self._emit_set(ap, var, [("name", con["name"])] + con["fields"], what)
        if con["bpy_type"] == "CHILD_OF" and con.get("inverse_matrix"):
            self._emit_matrix(ap, f"{var}.inverse_matrix", con["inverse_matrix"])
        for i, fields in enumerate(con.get("targets") or ()):
            ap(f"{var}_{i} = {var}.targets.new()")
            self._emit_set(ap, f"{var}_{i}", fields, f"{what}, bone {i + 1}")

    @staticmethod
    def _emit_matrix(ap, target, flat):
        """`flat` is column-major, as stored in the file."""
        ap(f"{target} = {BlendExporter._matrix_code(flat)}")

    @staticmethod
    def _matrix_code(flat):
        rows = ", ".join(vec_repr(flat[i::4]) for i in range(4))
        return f"Matrix(({rows}))"

    def _emit_gn_inputs(self, ap, mv, mod):
        """Geometry Nodes modifier inputs, by position in the interface."""
        tree = self.node_groups.get((mod.get("refs") or {}).get("node_group"))
        if not tree:
            return
        ids = [s["identifier"] for s in tree.get("interface", [])
               if s.get("flag", 1) & 1]
        menus = {s["identifier"] for s in tree.get("interface", [])
                 if s.get("menu") is not None}
        now, later = [], []
        for key, v in (mod.get("inputs") or {}).items():
            for i, ident in enumerate(ids):
                suffix = key[len(ident):]
                if ident and key.startswith(ident) and suffix in (
                        "", "_use_attribute", "_attribute_name"):
                    if isinstance(v, DataRef):
                        code, ready = self._ref_code(v)
                        if code:
                            (now if ready else later).append(((i, suffix), code))
                    elif suffix == "_use_attribute":
                        now.append(((i, suffix), repr(bool(v))))
                    elif v is not None:
                        if ident in menus:  # entries are numbered anew
                            entry = self._menu_of_group(tree, ident, v)
                            v = entry[1] if entry else v
                        now.append(((i, suffix), prop_repr(v)))
        for items, out in ((now, ap), (later, self._late.append)):
            if items:
                for line in self._call_lines(f"_gn_inputs({mv}, ", items):
                    out(line)

    def _gen_modifiers_constraints(self, L):
        ap = L.append
        has = any(i.get("modifiers") or i.get("constraints")
                  for i in self.objects_info)
        if not has:
            return
        ap("# --- Modifiers and constraints ---")
        for info in self.objects_info:
            ov = self._obj_vars.get(info["name"])
            if not ov:
                continue
            for mod in info.get("modifiers", []):
                if mod["bpy_type"] in MODIFIER_SKIP_TYPES:
                    ap(f"# Modifier '{mod['name']}' ({mod['bpy_type']}): "
                       "removed in newer versions of Blender, left out")
                    continue
                mv = f"{ov}_mod"
                what = f"Modifier '{mod['name']}'"
                ap(f"{mv} = _new({ov}.modifiers, {mod['name']!r}, "
                   f"{mod['bpy_type']!r})")
                fields = list(mod["fields"])
                if mod["class"] == "NodesModifierData":
                    group = (mod.get("refs") or {}).get("node_group")
                    if group:
                        fields.append(("node_group", DataRef("NodeTree", group)))
                self._emit_set(ap, mv, fields, what)
                self._emit_gn_inputs(ap, mv, mod)
                extra = mod["extra"]
                if "collision" in extra:
                    self._emit_set(ap, f"{ov}.collision", extra["collision"], what)
                if "particles" in extra:
                    system = extra["particles"]
                    settings = "None"
                    if system["settings"] in self.particles:
                        settings = "part_%d" % list(self.particles).index(
                            system["settings"])
                    ap(f"_particles({mv}, {system['name']!r}, {settings})")
                    self._emit_set(ap, f"{mv}.particle_system",
                                   system["fields"], what)
                self._emit_curve_maps(ap, mv, extra.get("curves"))
                self._emit_profile(ap, f"{mv}.custom_profile",
                                   extra.get("profile"))
                for i, target in enumerate(extra.get("projectors") or ()):
                    if target:
                        self._emit_set(ap, f"{mv}.projectors[{i}]", [
                            ("object", DataRef("Object", target))], what)
                if extra.get("vertices"):
                    ap(f"{mv}.vertex_indices_set({extra['vertices']})")
                if extra.get("rest_key"):
                    self._late.append(
                        f"{ov}.modifiers[{mod['name']!r}].settings.rest_shape_key"
                        f" = {ov}.data.shape_keys.key_blocks[{extra['rest_key']}]")
                if len(extra.get("inverse") or ()) == 16:
                    # changing the target resets it
                    self._late.append(
                        f"{ov}.modifiers[{mod['name']!r}].matrix_inverse = "
                        + self._matrix_code(extra["inverse"]))
                if extra.get("bound"):
                    self._bindings.append(
                        f"_bind({ov}, {mod['name']!r}, "
                        f"{BINDINGS[mod['bpy_type']][1]!r})")
                if ("MOD/" + mod["bpy_type"]) not in FIELD_MAPS and \
                        mod["class"] != "NodesModifierData":
                    # settings not known: raw values as a hint
                    ap(f"# {what} ({mod['class']}) raw values: "
                       f"{_dict_comment(mod['props'])}")
            for con in info.get("constraints", []):
                self._emit_constraint(ap, ov, f"{ov}_con", con)
            ap("")

    # -- Animation (keyframes per value) and drivers --------------------------
    def _emit_action(self, ap, owner, name, action, slot=None):
        """Create an action for `owner` with all its F-Curves."""
        curves = action["fcurves"]
        if slot and any(fc.get("slot") == slot for fc in curves):
            # one action can animate several data-blocks (Blender 4.4+)
            curves = [fc for fc in curves if fc.get("slot") == slot]
        if not slot and any(fc.get("slot") for fc in curves):
            # no slot chosen: the action has no effect on this owner
            ap(f"# {owner}: Action '{name}' without a slot, not assigned")
            return
        done = self._actions_done.get(name)
        if done:
            av, users = done
            ap(f"_use_action({owner}, {av}{', ' + users[slot] if slot in users else ''})")
            if slot in users:
                return
        else:
            av, users = f"action_{len(self._actions_done)}", {}
            self._actions_done[name] = av, users
            ap(f"{av} = bpy.data.actions.new(name={name!r})")
            self._emit_set(ap, av, action["fields"], f"Action '{name}'")
            ap(f"_use_action({owner}, {av})")
        users[slot] = owner
        self._emit_keys(ap, owner, av, curves)

    def _emit_keys(self, ap, owner, av, curves):
        for fc in curves:
            if not fc["keys"] and not fc["modifiers"]:
                continue
            path, idx = fc["rna_path"], fc["array_index"]
            ap(f"_keys({owner}, {av}, {path!r}, {idx}, [")
            for k in fc["keys"]:
                ap(f"    {self._key_code(k)},")
            tail = ", True" if fc.get("linear_extend") else ""
            if fc["modifiers"]:
                tail += f", modifiers={self._fmodifier_code(fc['modifiers'])}"
            if fc["mute"]:
                tail += ", mute=True"
            if fc["group"]:
                tail += f", group={fc['group']!r}"
            ap("]" + tail + ")")

    def _fmodifier_code(self, modifiers):
        return "[" + ", ".join(
            f"({kind!r}, {{"
            + ", ".join(f"{k!r}: {self._value_code(v)}" for k, v in fields)
            + f"}}, {self._value_code(tuple(extra)) if extra else None})"
            for kind, fields, extra in modifiers) + "]"

    def _emit_nla(self, ap, owner, tracks):
        for strip in [s for t in tracks for s in t["strips"]]:
            action = self.actions.get(strip["action"])
            if action:
                self._emit_action(ap, owner, strip["action"], action,
                                  strip["slot"])
            if strip["modifiers"]:
                self.warn(f"NLA strip '{strip['name']}': its modifiers are "
                          "not exported.")
        ap(f"_nla({owner}, [")
        for track in tracks:
            ap(f"    ({track['name']!r}, {dict(track['fields'])!r}, [")
            for s in track["strips"]:
                if s["action"] in self._actions_done:
                    start, end = s["start"], dict(s["fields"])["frame_end_ui"]
                    fields = [f for f in s["fields"] if f[0] != "frame_end_ui"]
                    fields += [("frame_start_raw", start), ("frame_end_raw", end)]
                    ap(f"        ({s['name']!r}, {self._actions_done[s['action']][0]}, "
                       f"{fnum(start)}, {{" + ", ".join(
                           f"{k!r}: {self._value_code(v)}" for k, v in fields) + "}),")
            ap("    ]),")
        ap("])")

    def _emit_anim(self, ap, owner, anim):
        """NLA tracks, active action and drivers of one owner."""
        if not anim:
            return
        if anim.get("nla"):
            self._emit_nla(ap, owner, anim["nla"])
        action = self.actions.get(anim["action"]) if anim["action"] else None
        if action and action.get("fcurves"):
            self._emit_action(ap, owner, anim["action"], action, anim["slot"])
        for drv in anim["drivers"]:
            self._emit_driver(ap, owner, drv)

    def _emit_driver(self, ap, owner, drv, path=None):
        path = drv["rna_path"] if path is None else path
        variables = []
        for var in drv.get("variables", []):
            kind = DRIVER_VAR_TYPE_MAP.get(var["type_int"], "SINGLE_PROP")
            targets = []
            for t in var.get("targets", []):
                props = []
                id_type = _id_type(t.get("idtype_int"), None)
                if kind == "SINGLE_PROP" and id_type and id_type != "OBJECT":
                    props.append(("id_type", repr(id_type)))
                ref = t.get("id")
                if ref is not None:
                    ref_code, _ready = self._ref_code(ref)
                    if ref_code is None:
                        self.warn(f"Driver {path}: target {ref.cls} "
                                  f"'{ref.name}' is not exported.")
                    else:
                        props.append(("id", ref_code))
                if t.get("data_path"):
                    props.append(("data_path", repr(t["data_path"])))
                if t.get("pchan_name"):
                    props.append(("bone_target", repr(t["pchan_name"])))
                if kind == "TRANSFORMS":
                    chan = int_val(t.get("transChan"))
                    if 0 <= chan < len(DRIVER_CHANNEL_MAP):
                        props.append(("transform_type",
                                      repr(DRIVER_CHANNEL_MAP[chan])))
                    mode = int_val(t.get("rotation_mode"))
                    if 0 < mode < len(DRIVER_ROTATION_MAP):
                        props.append(("rotation_mode",
                                      repr(DRIVER_ROTATION_MAP[mode])))
                if kind in ("TRANSFORMS", "LOC_DIFF"):
                    space = {4: "TRANSFORM_SPACE", 12: "LOCAL_SPACE"}.get(
                        int_val(t.get("flag")) & 12)
                    if space:
                        props.append(("transform_space", repr(space)))
                targets.append("{" + ", ".join(
                    f"{k!r}: {v}" for k, v in props) + "}")
            variables.append(f"({var['name']!r}, {kind!r}, [{', '.join(targets)}])")
        ap(f"_driver({owner}, {path!r}, {drv['array_index']}, "
           f"{DRIVER_TYPE_MAP.get(drv['type_int'], 'SCRIPTED')!r}, "
           f"{drv.get('expression') or ''!r}, {bool(drv.get('flag', 0) & 16)}, "
           f"[{', '.join(variables)}]{self._driver_curve(drv['curve'])})")

    def _driver_curve(self, curve):
        """Keys and modifiers of the curve that maps the value of a driver, if
        they change it: Blender creates two keys, before 5.0 a Generator."""
        keys, mods = curve["keys"], curve["modifiers"]
        if not mods and curve["linear_extend"] and [
                (k["frame"], k["value"]) for k in keys] == [(0, 0), (1, 1)]:
            return ""
        if not keys and (not mods or mods == [("GENERATOR", [], (0.0, 1.0))]):
            return ""
        code = ", ".join(self._key_code(k) for k in keys)
        return (f", ([{code}], {curve['linear_extend']}, "
                f"{self._fmodifier_code(curve['modifiers'])})")

    @staticmethod
    def _key_code(k):
        left, right = k.get("hl"), k.get("hr")
        return (f"({fnum(k['frame'])}, {fnum(k['value'])}, "
                f"{INTERP_MAP.get(k.get('ipo'), 'BEZIER')!r}, "
                f"{EASING_MAP.get(k.get('easing'), 'AUTO')!r}, "
                f"{vec_repr(left, 2) if left else None}, "
                f"{vec_repr(right, 2) if right else None}, "
                f"{HANDLE_MAP.get(k.get('h1'), 'FREE')!r}, "
                f"{HANDLE_MAP.get(k.get('h2'), 'FREE')!r})")

    def _gen_animation(self, L):
        if not self.options.get("include_animation", True):
            return
        ap = L.append
        ap("# --- Animation and drivers ---")
        # Assign the actions to the objects, write keyframes as values
        for info in self.objects_info:
            ov = self._obj_vars.get(info["name"])
            if not ov:
                continue
            anim = {"action": info.get("action_name"),
                    "slot": info.get("action_slot"),
                    "drivers": info.get("drivers", ()), "nla": info.get("nla")}
            if anim["action"] or anim["drivers"] or anim["nla"]:
                ap(f"# Animation of '{info['name']}'")
                self._emit_anim(ap, ov, anim)
                ap("")
        for var, anim in self._animated:
            self._emit_anim(ap, var, anim)
        # Shape key animation and drivers (stored at the key data-block)
        for _mname, _minfo in self.meshes.items():
            _kact_name = _minfo.get("key_action")
            anim = {"action": _kact_name, "slot": _minfo.get("key_slot"),
                    "drivers": _minfo["key_drivers"], "nla": _minfo["key_nla"]}
            if not _kact_name and not anim["drivers"] and not anim["nla"]:
                continue
            if not _minfo.get("shape_keys"):
                continue
            _ov = None
            for _oinfo in self.objects_info:
                if (_oinfo.get("data_name") == _mname
                        and _oinfo.get("data_class") == "Mesh"):
                    _ov = self._obj_vars.get(_oinfo["name"])
                    break
            if not _ov:
                continue

            ap(f"# Shape key animation of '{_mname}'")
            self._emit_anim(ap, f"{_ov}.data.shape_keys", anim)
            ap("")
        # Actions and slots that nothing uses right now (a library of poses
        # and movements, or the action of an Action constraint)
        later = set()  # written with the compositor
        for tree in self._compositor_trees():
            anim = tree.get("anim") or {}
            later.add(anim.get("action"))
            later |= {s["action"] for t in anim.get("nla") or ()
                      for s in t["strips"]}
        for aname, act in self.actions.items():
            if aname in later:
                continue
            av, users = self._actions_done.get(aname, (None, {}))
            unused = {}
            for fc in act["fcurves"]:
                slot = fc.get("slot")
                if (av is None or slot is not None) and slot not in users:
                    unused.setdefault(slot, []).append(fc)
            if av is None:
                av = f"action_{len(self._actions_done)}"
                self._actions_done[aname] = av, {}
                ap(f"# Action '{aname}', not in use")
                ap(f"{av} = bpy.data.actions.new(name={aname!r})")
                self._emit_set(ap, av, act["fields"], f"Action '{aname}'")
            for slot, curves in unused.items():
                owner = act["slots"].get(slot) or (
                    _id_type(act["idroot"]), "Legacy Slot")
                self._emit_keys(ap, repr(owner), av, curves)
            if unused:
                ap("")

    # -- Texts ----------------------------------------------------------------
    def _gen_texts(self, L):
        if not self.texts:
            return
        ap = L.append
        ap("# --- Text blocks ---")
        for ti, (name, info) in enumerate(self.texts.items()):
            content = info["content"]
            ap(f"# Text: {name} ({len(content)} characters)")
            ap(f"_text_{ti} = bpy.data.texts.new(name={name!r})")
            # one string literal per line, so nothing in the text can end the
            # string or be mistaken for a comment
            lines = content.split("\n")
            ap(f"_text_{ti}.write(")
            for i, line in enumerate(lines):
                ap("    " + repr(line + ("\n" if i < len(lines) - 1 else "")))
            ap(")")
            ap("")

    # -- Scene / world --------------------------------------------------------
    def _gen_scenes_create(self, L):
        """The startup scene becomes the active scene of the file; others
        are added. World, camera and settings follow at the end."""
        if not self.scenes_info:
            self.scenes_info = [dict(DEFAULT_SCENE, root=(
                [o["name"] for o in self.objects_info], []))]
        ap = L.append
        ap("# --- Scenes ---")
        for si, sc in enumerate(self.scenes_info):
            if si == 0:
                ap("scene_0 = bpy.context.scene")
                if sc["name"]:
                    ap(f"scene_0.name = {sc['name']!r}")
            else:
                ap(f"scene_{si} = bpy.data.scenes.new({sc['name']!r})")
        ap("")

    def _gen_scene_world(self, L):
        ap = L.append
        ap("# --- Worlds ---")
        world_vars = {}
        for wi, (name, info) in enumerate(self.worlds.items()):
            wv = world_vars[name] = f"world_{wi}"
            ap(f"{wv} = bpy.data.worlds.new(name={name!r})")
            self._emit_set(ap, wv, info["fields"], f"World '{name}'")
            self._emit_block(ap, wv, info)
            self._emit_idprops(ap, wv, info["idprops"])
            if info["nodetree"].get("nodes"):
                self._gen_node_tree(L, info["nodetree"], f"nt_w{wi}", f"w{wi}", wv)
        ap("")
        ap("# --- Scene settings ---")
        for si, sc in enumerate(self.scenes_info):
            fields = [
                ("frame_start", sc["frame_start"]),
                ("frame_end", sc["frame_end"]),
                ("frame_current", sc["frame_current"]),
                ("render.resolution_x", sc["res_x"]),
                ("render.resolution_y", sc["res_y"])]
            if sc["fps"]:
                fields.append(("render.fps", sc["fps"]))
            if sc.get("fps_base") not in (None, 1.0):
                fields.append(("render.fps_base", sc["fps_base"]))
            if sc["engine"] and sc["engine"] not in (
                    "BLENDER_RENDER", "BLENDER_GAME"):  # removed in 2.80
                eevee = ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT")
                fields.append(("render.engine",
                               eevee if sc["engine"] in eevee else sc["engine"]))
            if sc.get("camera"):
                fields.append(("camera", DataRef("Object", sc["camera"])))
            self._animated.append((f"scene_{si}", sc.get("anim")))
            self._emit_curve_maps(ap, f"scene_{si}", sc.get("curves"))
            self._emit_set(ap, f"scene_{si}", fields + sc["fields"],
                           f"Scene '{sc['name']}'")
            self._emit_idprops(ap, f"scene_{si}", sc.get("idprops"))
            for mark, frame, camera in sc.get("markers", ()):
                ap(f"_mark = scene_{si}.timeline_markers.new({mark!r}, frame={frame})")
                if camera in self._obj_vars:
                    ap(f"_mark.camera = {self._obj_vars[camera]}")
            if sc.get("world") in world_vars:
                ap(f"scene_{si}.world = {world_vars[sc['world']]}")
            ap("")

    def _gen_view_layers(self, L):
        """At the very end: hidden objects cannot be used by operators."""
        ap = L.append
        for si, sc in enumerate(self.scenes_info):
            layers = sc.get("view_layers") or ()
            if layers:
                ap(f"# --- View layers of '{sc['name']}' ---")
            for vi, info in enumerate(layers):
                name = info["name"] or "ViewLayer"
                if vi:
                    ap(f"_layer = scene_{si}.view_layers.new({name!r})")
                else:
                    ap(f"_layer = scene_{si}.view_layers[0]")
                    ap(f"_layer.name = {name!r}")
                self._emit_set(ap, "_layer", info["fields"],
                               f"View layer '{name}'")
                for aov, kind in info["aovs"]:
                    ap("_aov = _layer.aovs.add()")
                    ap(f"_aov.name, _aov.type = {aov!r}, {kind!r}")
                for group in info["lightgroups"]:
                    ap(f"_layer.lightgroups.add(name={group!r})")
                self._emit_idprops(ap, "_layer", info["idprops"])
                args = "".join(f", {k}={v!r}" for k, v in (
                    ("collections", info["collections"]),
                    ("hidden", info["hidden"]), ("active", info["active"]))
                    if v)
                if args:
                    ap(f"_view_layer(_layer{args})")
        ap("")

    # -- Statistics -----------------------------------------------------------
    def stats(self):
        return {
            "filename": self.filename,
            "blender_version": self.version_str,
            "file_size": len(self.raw),
            "objects": len(self.objects_info),
            "meshes": len(self.meshes),
            "materials": len(self.materials),
            "curves": len(self.curves),
            "actions": len(self.actions),
            "texts": len(self.texts),
            "images": len(self.images),
            "vertices": self.total_verts,
            "polygons": self.total_polys,
            "declared_vertices": sum(int(m.get("totvert") or 0) for m in self.meshes.values()),
            "declared_polygons": sum(int(m.get("totpoly") or 0) for m in self.meshes.values()),
            "truncated": self._truncated,
            "reduced": getattr(self, "_reduced", False),
            "auto_target": getattr(self, "_auto_target", None),
            "object_names": [o["name"] for o in self.objects_info],
            "object_types": [o["bpy_type"] for o in self.objects_info],
        }


def _dict_comment(d, max_len=500):
    try:
        s = json.dumps(d, default=lambda x: repr(x), ensure_ascii=False)
    except Exception:
        try:
            s = repr(d)
        except Exception:
            s = str(d)
    if len(s) > max_len:
        s = s[:max_len] + " ... (shortened)"
    # safe for comments: no line breaks
    return s.replace("\n", " ")


# ----------------------------------------------------------------------
# 3D preview
# ----------------------------------------------------------------------
_EULER_AXES = {1: "XYZ", 2: "XZY", 3: "YXZ", 4: "YZX", 5: "ZXY", 6: "ZYX"}


def _m4_inv(M):
    """Inverse of an affine matrix; a flattened one gives the identity."""
    (a, b, c, x), (d, e, f, y), (g, h, i, z) = M[:3]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-18:
        return _m4_identity()
    R = (((e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det),
         ((f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det),
         ((d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det))
    return tuple(r + (-(r[0] * x + r[1] * y + r[2] * z),) for r in R) + (
        (0.0, 0.0, 0.0, 1.0),)


def _m4_move(v):
    return ((1.0, 0.0, 0.0, v[0]), (0.0, 1.0, 0.0, v[1]),
            (0.0, 0.0, 1.0, v[2]), (0.0, 0.0, 0.0, 1.0))


def _m4_dna(values):
    """Matrix from a file: 16 numbers, column by column. None if unusable."""
    values = list(values or ())
    if values and isinstance(values[0], (tuple, list)):
        values = [v for row in values for v in row]
    if len(values) != 16 or not any(values):
        return None
    s = [float(v) for v in values]
    return tuple(tuple(s[c * 4 + r] for c in range(4)) for r in range(4))


def _m4_rotation(mode, euler, quat, axis, angle):
    """Rotation with the mode numbers of Blender files."""
    if mode == 0:
        return _quat_mat(quat)
    if mode == -1:
        return _axisangle_mat(axis, angle)
    M = _m4_identity()
    for ax in _EULER_AXES.get(mode, "XYZ"):
        k = "XYZ".index(ax)
        M = _m4_mul(_rot_axis_mat(k, euler[k]), M)
    return M


def _m4_scaled(M, s):
    return tuple((r[0] * s[0], r[1] * s[1], r[2] * s[2], r[3]) for r in M)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _unit(v, default=(0.0, 0.0, 1.0)):
    n = math.sqrt(_dot(v, v))
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-12 else default


def _nurbs_weights(count, order, flag, resolution):
    """Weights of the control points at the sample points of a NURBS curve:
    [[(index, weight)]]. Flag bits: 1 cyclic, 2 endpoint, 4 Bezier."""
    if count < 2:
        return [[(0, 1.0)]]
    order = max(2, min(order, count))
    cyclic = flag & 1
    total = count + order + (order - 1 if cyclic else 0)
    # Blender's rules for the knots
    ends, bezier = flag & 2, flag & 4
    inner = order - 1 if bezier else 1
    left = (order - (1 if cyclic else 0) if ends
            else min(2, inner) if bezier else 1)
    tail = 2 * order - 1 if cyclic else order if ends else 0
    current = 0.0
    knots = []
    if ends and cyclic:
        knots, current = [0.0], 1.0
    while len(knots) < total - tail:
        knots.append(current)
        left -= 1
        if left == 0:
            current += 1.0
            left = inner
    for i in range(tail):
        knots.append(current + knots[i] - knots[0])
    last = count + order - 1 if cyclic else count
    spans = [i for i in range(order - 1, last) if knots[i + 1] > knots[i]]
    if not spans or cyclic and bezier and count % (order - 1):
        return [[(i, 1.0)] for i in range(count)]
    steps = max(1, resolution)
    samples = [(span, k / steps) for span in spans for k in range(steps)]
    if not cyclic:
        samples.append((spans[-1], 1.0))
    out = []
    for span, part in samples:
        t = knots[span] + (knots[span + 1] - knots[span]) * part
        basis = [1.0]
        for k in range(1, order):
            new = [0.0] * (k + 1)
            for j, value in enumerate(basis):
                low, high = knots[span - k + 1 + j], knots[span + 1 + j]
                f = (t - low) / (high - low) if high > low else 0.0
                new[j] += value * (1.0 - f)
                new[j + 1] += value * f
            basis = new
        out.append([((span - order + 1 + j) % count, w)
                    for j, w in enumerate(basis) if w])
    return out


def _nurbs_point(points, weights):
    """Point of a rational curve; the points are (x, y, z, w)."""
    x = y = z = w = 0.0
    for i, b in weights:
        p = points[i]
        b *= p[3] if len(p) > 3 else 1.0
        x, y, z, w = x + p[0] * b, y + p[1] * b, z + p[2] * b, w + b
    return (x / w, y / w, z / w) if w else (x, y, z)


def _area(loop):
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(loop, loop[1:] + loop[:1])) / 2.0


def _inside(p, loop):
    hit = False
    for a, b in zip(loop, loop[1:] + loop[:1]):
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (
                (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]):
            hit = not hit
    return hit


def _depths(loops):
    """How many of the other outlines are around each one."""
    return [sum(_inside(a[0], b) for b in loops if b is not a) for a in loops]


def _cut(p, q, poly):
    """Whether the line p-q cuts an edge of the polygon."""
    def side(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return any(q not in (a, b) and side(a, b, p) * side(a, b, q) < 0
               and side(p, q, a) * side(p, q, b) < 0
               for a, b in zip(poly, poly[1:] + poly[:1]))


def _fill_outlines(loops):
    """Areas of flat outlines: one polygon of points per area. Holes are
    connected to the outline around them by a pair of edges."""
    loops = [lo for lo in loops if len(lo) > 2]
    depth, out = _depths(loops), []
    for outer, level in zip(loops, depth):
        if level % 2:
            continue
        poly = outer if _area(outer) > 0 else outer[::-1]
        holes = [h if _area(h) < 0 else h[::-1] for h, d in zip(loops, depth)
                 if d == level + 1 and _inside(h[0], outer)]
        for hole in sorted(holes, key=lambda h: -max(p[0] for p in h)):
            i = max(range(len(hole)), key=lambda k: hole[k][0])
            p = hole[i]
            order = sorted(range(len(poly)),
                           key=lambda k: math.dist(poly[k], p))
            j = next((k for k in order if not _cut(p, poly[k], poly)),
                     order[0])
            poly = poly[:j + 1] + hole[i:] + hole[:i + 1] + poly[j:]
        out.append(poly)
    return out


class _Shape:
    """Geometry of one object while the preview is made. A tag is the
    material number * 2, + 1 for smooth faces. uvs and weights can be None."""
    __slots__ = ("verts", "faces", "tags", "uvs", "weights", "lines", "sharp")

    def __init__(self, verts=(), faces=(), tags=()):
        self.verts, self.faces = list(verts), list(faces)
        self.tags = list(tags)
        self.uvs = self.weights = None
        self.lines, self.sharp = [], set()

    def add(self, verts, faces, tag):
        base = len(self.verts)
        self.verts += verts
        self.faces += [[i + base for i in f] for f in faces]
        self.tags += [tag] * len(faces)

    def face_normal(self, face):
        x = y = z = 0.0
        p = self.verts[face[-1]]
        for i in face:
            q = self.verts[i]
            x += (p[1] - q[1]) * (p[2] + q[2])
            y += (p[2] - q[2]) * (p[0] + q[0])
            z += (p[0] - q[0]) * (p[1] + q[1])
            p = q
        return x, y, z

    def normals(self):
        out = [[0.0, 0.0, 0.0] for _ in self.verts]
        for face in self.faces:
            n = self.face_normal(face)
            for i in face:
                o = out[i]
                o[0] += n[0]
                o[1] += n[1]
                o[2] += n[2]
        return [_unit(n) for n in out]

    def copy(self, matrix, count, names=None):
        """Append `count` copies, each moved from the one before."""
        size, faces, tags = len(self.verts), self.faces[:], self.tags[:]
        verts, lines, sharp = self.verts[:], self.lines[:], list(self.sharp)
        uvs, weights = self.uvs, self.weights
        step = -1 if _dot(_cross(matrix[0], matrix[1]), matrix[2]) < 0 else 1
        for k in range(1, count + 1):
            base = size * k
            verts = [_m4_apply(matrix, v) for v in verts]
            self.verts += verts
            turn = step ** k
            self.faces += [[i + base for i in f[::turn]] for f in faces]
            self.tags += tags
            if uvs is not None:
                self.uvs = self.uvs + [u[::turn] for u in uvs]
            if weights is not None:
                self.weights = self.weights + [
                    [((names or {}).get(b, b), w) for b, w in row]
                    for row in weights]
            self.lines += [(a + base, b + base) for a, b in lines]
            self.sharp.update((a + base, b + base) for a, b in sharp)


def _mixed(rows):
    """Mean of several rows of (bone, weight)."""
    total = {}
    for row in rows:
        for b, w in row:
            total[b] = total.get(b, 0.0) + w / len(rows)
    return list(total.items())


def _subdivide(shape, simple):
    """One step of Catmull-Clark subdivision, or of plain division."""
    verts, faces, sharp = shape.verts, shape.faces, shape.sharp
    count = len(verts)
    edges = {}   # edge -> [number, faces, sum of their centres]
    centres = []
    around = [[0, 0.0, 0.0, 0.0] for _ in verts]  # faces, their centres
    for face in faces:
        n = len(face)
        x = sum([verts[i][0] for i in face]) / n
        y = sum([verts[i][1] for i in face]) / n
        z = sum([verts[i][2] for i in face]) / n
        centres.append((x, y, z))
        prev = face[-1]
        for i in face:
            e = edges.setdefault((i, prev) if i < prev else (prev, i),
                                 [len(edges), 0, 0.0, 0.0, 0.0])
            for s, k in ((e, 1), (around[i], 0)):
                s[k] += 1
                s[k + 1] += x
                s[k + 2] += y
                s[k + 3] += z
            prev = i
    middle = []
    # edges at a vertex and their middles, the same for hard edges
    rings = [[0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0] for _ in verts]
    for (a, b), e in edges.items():
        va, vb = verts[a], verts[b]
        mid = ((va[0] + vb[0]) / 2, (va[1] + vb[1]) / 2, (va[2] + vb[2]) / 2)
        hard = e[1] != 2 or (a, b) in sharp
        middle.append(mid if simple or hard else (
            (va[0] + vb[0] + e[2]) / 4, (va[1] + vb[1] + e[3]) / 4,
            (va[2] + vb[2] + e[4]) / 4))
        for s in (rings[a], rings[b]):
            for k in (0, 4) if hard else (0,):
                s[k] += 1
                s[k + 1] += mid[0]
                s[k + 2] += mid[1]
                s[k + 3] += mid[2]
    moved = list(verts)
    if not simple:
        for i, s in enumerate(rings):
            v, f, n = verts[i], around[i], s[0]
            if s[4] == 2:
                moved[i] = tuple([v[a] / 2 + s[5 + a] / 4 for a in (0, 1, 2)])
            elif s[4] < 2 and f[0]:
                moved[i] = tuple([
                    (f[1 + a] / f[0] + 2 * s[1 + a] / n + (n - 3) * v[a]) / n
                    for a in (0, 1, 2)])
    new = _Shape(moved + middle + centres)
    first = count + len(middle)
    new.uvs = [] if shape.uvs is not None else None
    for f, face in enumerate(faces):
        n = len(face)
        mids = []
        for k, i in enumerate(face):
            j = face[k - 1]
            mids.append(count + edges[(i, j) if i < j else (j, i)][0])
        for k, i in enumerate(face):
            new.faces.append([i, mids[(k + 1) % n], first + f, mids[k]])
        new.tags += [shape.tags[f]] * n
        if new.uvs is not None:
            uv = shape.uvs[f]
            c = (sum(u[0] for u in uv) / n, sum(u[1] for u in uv) / n)
            half = [((uv[k][0] + uv[k - 1][0]) / 2,
                     (uv[k][1] + uv[k - 1][1]) / 2) for k in range(n)]
            new.uvs += [[uv[k], half[(k + 1) % n], c, half[k]]
                        for k in range(n)]
    if shape.weights is not None:
        w = shape.weights
        new.weights = w + [_mixed((w[a], w[b])) for a, b in edges] + [
            _mixed([w[i] for i in face]) for face in faces]
    new.sharp = {p for a, b in sharp if (a, b) in edges
                 for p in ((a, count + edges[a, b][0]),
                           (b, count + edges[a, b][0]))}
    new.lines = shape.lines
    return new


def _thinned(shape, limit):
    """Fewer faces for a huge mesh. Neighbouring vertices are merged; where
    that would remove small separate parts (leaves, grass), some whole parts
    are kept instead and made larger."""
    verts, faces = shape.verts, shape.faces
    if len(faces) <= limit:
        return shape
    parent = list(range(len(verts)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for face in faces:
        a = root(face[0])
        for i in face[1:]:
            parent[root(i)] = a
    parts = {}
    for f, face in enumerate(faces):
        parts.setdefault(root(face[0]), []).append(f)
    new = _Shape()
    new.uvs = [] if shape.uvs is not None else None

    def keep(f, face):
        new.faces.append(face)
        new.tags.append(shape.tags[f])
        if new.uvs is not None:
            new.uvs.append(shape.uvs[f][:len(face)])
    small = [part for part in parts.values() if len(part) <= 200]
    total = sum(map(len, small))
    if small:
        step = len(faces) / limit
        for k in range(int(len(small) / step)):
            part, index = small[int(k * step)], {}
            for f in part:
                for i in faces[f]:
                    index.setdefault(i, len(new.verts) + len(index))
                keep(f, [index[i] for i in faces[f]])
            c = [sum(verts[i][a] for i in index) / len(index)
                 for a in (0, 1, 2)]
            new.verts += [tuple(c[a] + (verts[i][a] - c[a]) * math.sqrt(step)
                                for a in (0, 1, 2)) for i in index]
    big = [f for part in parts.values() if len(part) > 200 for f in part]
    if not big:
        return new
    limit = max(500, limit * (len(faces) - total) / len(faces))
    used = {i for f in big for i in faces[f]}
    low = [min(verts[i][a] for i in used) for a in (0, 1, 2)]
    area = sum(math.dist(shape.face_normal(faces[f]), (0, 0, 0))
               for f in big) / 2
    size = math.sqrt(area / limit) or 1.0
    for _ in range(10):
        cells, at = {}, {}
        for i in used:
            v = verts[i]
            c = cells.setdefault(tuple(
                [int((v[a] - low[a]) / size) for a in (0, 1, 2)]),
                [len(cells), 0, 0.0, 0.0, 0.0])
            at[i] = c[0]
            c[1] += 1
            c[2] += v[0]
            c[3] += v[1]
            c[4] += v[2]
        kept = {}
        for f in big:
            face = list(dict.fromkeys([at[i] for i in faces[f]]))
            if len(face) > 2:
                kept.setdefault(frozenset(face), (f, face))
        if len(kept) <= limit * 1.2:
            break
        size *= 1.25
    base = len(new.verts)
    new.verts += [(c[2] / c[1], c[3] / c[1], c[4] / c[1])
                  for c in cells.values()]
    for f, face in kept.values():
        keep(f, [i + base for i in face])
    return new


class ScenePreview:
    """What the 3D viewer of the web UI shows: the visible geometry of the
    current scene with materials, textures and movement. Modifiers, curves
    and texts are rebuilt as far as needed to recognize them; the generated
    script contains the real ones. Whatever is missing is listed in notes."""

    MAX_FACES = 1000000
    MAX_ITEMS = 60000
    # these do not change the shape
    MINOR = {"WELD", "TRIANGULATE", "WEIGHTED_NORMAL", "NORMAL_EDIT",
             "UV_PROJECT", "UV_WARP", "COLLISION", "DATA_TRANSFER",
             "SURFACE", "VERTEX_WEIGHT_EDIT", "VERTEX_WEIGHT_MIX",
             "VERTEX_WEIGHT_PROXIMITY"}

    def __init__(self, exp):
        self.exp = exp
        self.objects = {o["name"]: o for o in exp.objects_info}
        scenes = exp.scenes_info or [{}]
        self.scene = next((s for s in scenes if s.get("current")), scenes[0])
        self.max_faces = _env_int("BLEND2CODE_PREVIEW_MAX_FACES",
                                  self.MAX_FACES)
        self.notes = {}
        self.geoms, self._geom_of = [], {}
        self.looks, self._look_of = [], {}
        self.images, self._image_of = [], {}
        self.items, self.frames = [], []
        self._worlds, self._moving = {}, {}
        self._poses, self._channels = {}, {}

    def note(self, what, name):
        self.notes.setdefault(what, {})[name] = True

    # -- Objects ---------------------------------------------------------
    def _visible(self):
        """Names of the objects that the viewport of the scene shows."""
        layers = self.scene.get("view_layers") or [{}]
        states = dict(layers[0].get("collections") or ())
        hidden = set(layers[0].get("hidden") or ())
        names = {}

        def walk(objects, children, path, excluded):
            if not excluded:
                names.update(dict.fromkeys(objects))
            for child in children:
                info = self.exp.collections.get(child)
                here = path + (child,)
                state = states.get(here, {})
                if info is None or len(path) > 60 \
                        or state.get("hide_viewport") \
                        or dict(info["fields"]).get("hide_viewport"):
                    continue
                walk(info["objects"], info["children"], here,
                     state.get("exclude", excluded))
        walk(*(self.scene.get("root") or ((), ())), (), False)
        # without information about the scene: everything
        return [n for n in names or self.objects if n in self.objects
                and n not in hidden
                and not self.objects[n].get("hide_viewport")]

    def _curves_of(self, info):
        """Animated channels of an object: {path: {index: keys}}."""
        name = info["name"]
        if name not in self._channels:
            out, slot = {}, info.get("action_slot")
            act = self.exp.actions.get(info.get("action_name") or "") or {}
            for fc in act.get("fcurves") or ():
                if slot and fc.get("slot") not in (None, 0, slot):
                    continue
                if fc.get("keys") and not fc.get("mute"):
                    out.setdefault(fc["rna_path"], {})[
                        int(fc.get("array_index") or 0)] = sorted(
                            fc["keys"], key=lambda k: k["frame"])
            self._channels[name] = out
        return self._channels[name]

    @staticmethod
    def _animated(channels, path, values, frame):
        values = list(values)
        if frame is not None:
            for i, keys in (channels.get(path) or {}).items():
                if i < len(values):
                    values[i] = _eval_fcurve_keys(keys, frame)
        return values

    def _moves(self, name, depth=0):
        """Whether the object changes its place during the animation."""
        if name not in self._moving:
            self._moving[name] = False  # guards against circles
            info = self.objects.get(name)
            if info is None:
                return False
            own = any(p.startswith(("location", "scale", "rotation_",
                                    "delta_")) for p in self._curves_of(info))
            parent = info.get("parent_name")
            if parent and not own and depth < 100:
                own = self._moves(parent, depth + 1) or (
                    int_val(info.get("parent_type")) == 7
                    and self._pose_moves(parent))
            self._moving[name] = own
        return self._moving[name]

    def _pose_moves(self, name):
        info = self.objects.get(name)
        return info is not None and any(
            p.startswith("pose.bones[") for p in self._curves_of(info))

    def _local(self, info, frame):
        ch = self._curves_of(info)

        def value(path, key, default):
            return self._animated(ch, path, _v3(info.get(key), default), frame)
        loc = value("location", "loc", (0, 0, 0))
        dloc = value("delta_location", "dloc", (0, 0, 0))
        scale = value("scale", "scale", (1, 1, 1))
        dscale = value("delta_scale", "dsize", (1, 1, 1))
        mode = int_val(info.get("rotmode"), 1)
        angle = self._animated(
            ch, "rotation_axis_angle",
            [info.get("rot_angle") or 0.0,
             *_v3(info.get("rot_axis"), (0, 1, 0))], frame)
        euler = value("rotation_euler", "rot", (0, 0, 0))
        if mode > 0:
            euler = [a + b for a, b in zip(euler, value(
                "delta_rotation_euler", "drot", (0, 0, 0)))]
        R = _m4_rotation(mode, euler, self._animated(
            ch, "rotation_quaternion", info.get("quat") or (1, 0, 0, 0),
            frame), angle[1:], angle[0])
        M = _m4_mul(_m4_move([a + b for a, b in zip(loc, dloc)]), R)
        return _m4_scaled(M, [a * b for a, b in zip(scale, dscale)])

    def world(self, name, frame=None, depth=0):
        """World matrix of an object; frame None means as saved."""
        info = self.objects.get(name)
        if info is None or depth > 100:
            return _m4_identity()
        if not self._moves(name):
            frame = None
        key = (name, frame)
        if key in self._worlds:
            return self._worlds[key]
        M = self._local(info, frame)
        parent = info.get("parent_name")
        if parent in self.objects:
            P = self.world(parent, frame, depth + 1)
            kind = int_val(info.get("parent_type"))
            if kind == 7:
                P = _m4_mul(P, self._bone_tail(
                    parent, info.get("parent_bone"), frame))
            elif kind in (5, 6):
                P = _m4_mul(P, self._on_vertices(parent, (
                    info.get("parent_vertices") or ())[:1 if kind == 5
                                                       else 3]))
            inverse = _m4_dna(info.get("parentinv")) or _m4_identity()
            M = _m4_mul(P, _m4_mul(inverse, M))
        self._worlds[key] = M
        return M

    def _on_vertices(self, name, numbers):
        mesh = self.exp.meshes.get(self.objects[name].get("data_name")) or {}
        verts = mesh.get("verts") or ()
        points = [verts[i] for i in numbers if 0 <= i < len(verts)]
        if not points:
            return _m4_identity()
        return _m4_move([sum(p[a] for p in points) / len(points)
                         for a in (0, 1, 2)])

    # -- Armatures -------------------------------------------------------
    def _bones(self, name):
        arm = self.exp.armatures.get(self.objects[name].get("data_name")) or {}
        return {b["name"]: b for b in arm.get("bones") or ()}

    @staticmethod
    def _rest(bone):
        return _m4_dna(bone.get("matrix")) or _m4_move(bone["head"])

    def _bone_tail(self, name, bone, frame):
        """Where an object hangs that has a bone as its parent."""
        item = self._bones(name).get(bone)
        if item is None:
            return _m4_identity()
        P = self.pose(name, frame)[bone]
        if item["flag"] & 8388608:  # relative to the rest position
            return _m4_mul(P, _m4_inv(self._rest(item)))
        return _m4_mul(P, _m4_move(
            (0.0, math.dist(item["head"], item["tail"]), 0.0)))

    def pose(self, name, frame=None):
        """Matrices of the posed bones in the space of the armature."""
        if not self._pose_moves(name):
            frame = None
        if (name, frame) in self._poses:
            return self._poses[name, frame]
        info = self.objects[name]
        arm = self.exp.armatures.get(info.get("data_name")) or {}
        saved, channels = info.get("pose") or {}, self._curves_of(info)
        at_rest = dict(arm.get("fields") or ()).get("pose_position") == "REST"
        out, rests = {}, {}
        for bone in arm.get("bones") or ():  # parents come first
            n = bone["name"]
            rest = rests[n] = out[n] = self._rest(bone)
            entry = saved.get(n) or {}
            stored = _m4_dna(entry.get("matrix"))
            if at_rest:
                continue
            if stored and frame is None:
                out[n] = stored
                continue
            if entry.get("constraints"):
                self.note("constraints of bones during the animation", name)

            def value(prop, key, default, entry=entry, n=n):
                return self._animated(channels, f'pose.bones["{n}"].{prop}',
                                      entry.get(key) or default, frame)
            angle = value("rotation_axis_angle", "axis_angle", [
                entry.get("rotangle") or 0.0,
                *(entry.get("rotaxis") or (0, 1, 0))])
            M = _m4_mul(
                _m4_move(value("location", "loc", (0, 0, 0))),
                _m4_rotation(int_val(entry.get("rotmode")),
                             value("rotation_euler", "eul", (0, 0, 0)),
                             value("rotation_quaternion", "quat",
                                   (1, 0, 0, 0)), angle[1:], angle[0]))
            M = _m4_mul(rest, _m4_scaled(M, value("scale", "size",
                                                  (1, 1, 1))))
            parent = bone.get("parent")
            if parent in out:
                M = _m4_mul(_m4_mul(out[parent], _m4_inv(rests[parent])), M)
            out[n] = M
        self._poses[name, frame] = out
        return out

    def _bone_matrices(self, name, rig, bones, frame):
        """Movement of each bone in the space of the object."""
        W = _m4_mul(_m4_inv(self.world(rig, frame)), self.world(name, frame))
        back, pose, items = _m4_inv(W), self.pose(rig, frame), self._bones(rig)
        return [_m4_mul(back, _m4_mul(_m4_mul(
            pose[b], _m4_inv(self._rest(items[b]))), W)) for b in bones]

    def _rig(self, info):
        """Armature that deforms the object."""
        rig = None
        if info["bpy_type"] == "MESH":
            for mod in info.get("modifiers") or ():
                if mod.get("bpy_type") == "ARMATURE" and dict(
                        mod.get("fields") or ()).get(
                            "show_viewport") is not False:
                    rig = rig or (mod.get("refs") or {}).get("object")
            if not rig and int_val(info.get("parent_type")) == 4:
                rig = info.get("parent_name")
        return rig if rig in self.objects and self.objects[rig][
            "bpy_type"] == "ARMATURE" else None

    def _weights(self, mesh, rig):
        """Bones that deform and the rows of (bone, weight) of a mesh."""
        bones = [n for n, b in self._bones(rig).items()
                 if dict(b["fields"]).get("use_deform") is not False]
        known = {i: g for i, g in enumerate(mesh.get("vertex_groups") or ())
                 if g in bones}
        rows = mesh.get("vgroup_weights") or ()
        if not known or not any(rows):
            return bones, None
        rows = [[(known[g], w) for g, w in row if g in known and w > 0]
                for row in rows[:len(mesh["verts"])]]
        return bones, rows + [[]] * (len(mesh["verts"]) - len(rows))

    def _skin(self, shape, name, rig, bones):
        """Bend the shape, or let the viewer do it for every frame."""
        number = {b: i for i, b in enumerate(bones)}
        rows = []
        for row in shape.weights:
            row = sorted(((w, number[b]) for b, w in row if b in number),
                         reverse=True)[:4]
            total = sum(w for w, _b in row) or 1.0
            rows.append([(b, w / total) for w, b in row])
        if self._pose_moves(rig) and len(self.frames) > 1:
            index, weight, mats = array("H"), array("f"), array("f")
            for row in rows:
                row = row + [(0, 0.0)] * (4 - len(row))
                index.extend(b for b, _w in row)
                weight.extend(w for _b, w in row)
            for frame in self.frames:
                for M in self._bone_matrices(name, rig, bones, frame):
                    for r in M[:3]:
                        mats.extend(r)
            return {"bones": len(bones), "bi": _packed(index),
                    "bw": _packed(weight), "bm": _packed(mats)}
        mats = self._bone_matrices(name, rig, bones, None)
        for i, row in enumerate(rows):
            if row:
                v = shape.verts[i]
                moved = [(w, _m4_apply(mats[b], v)) for b, w in row]
                shape.verts[i] = tuple([sum([w * p[a] for w, p in moved])
                                        for a in (0, 1, 2)])
        return {}

    # -- Geometry --------------------------------------------------------
    def geometry(self, info):
        """Number of the geometry of an object, None without one."""
        kind, data = info["bpy_type"], info.get("data_name")
        rig = self._rig(info)
        alone = info.get("modifiers") or rig or kind == "META"
        key = (kind, data, info["name"] if alone else None)
        if key in self._geom_of:
            return self._geom_of[key]
        self._geom_of[key] = None
        extra, shape, bones = {}, None, ()
        curve = self.exp.curves.get(data)
        if kind == "MESH" and self.exp.meshes.get(data):
            mesh = self.exp.meshes[data]
            shape = self._mesh_shape(mesh, info)
            if rig and shape:
                bones, shape.weights = self._weights(mesh, rig)
        elif kind == "FONT" and curve:
            extra["text"], shape = self._text(curve), _Shape()
        elif kind in ("CURVE", "SURFACE") and curve:
            shape = (self._surface_shape if kind == "SURFACE"
                     else self._curve_shape)(info, curve)
        elif kind == "META":
            shape = self._meta_shape(info)
        elif kind not in ("MESH", "EMPTY", "ARMATURE", "CAMERA", "LIGHT",
                          "LATTICE", "SPEAKER", "LIGHT_PROBE"):
            self.note("hair curves, point clouds, volumes and grease pencil",
                      info["name"])
        if shape is None:
            if any(m.get("bpy_type") == "NODES"
                   for m in info.get("modifiers") or ()):
                self.note("Geometry Nodes", info["name"])
            return None
        shape = self._modified(shape, info, rig)
        if shape.weights is not None:
            extra.update(self._skin(shape, info["name"], rig, bones))
        if not shape.faces and not shape.lines and "text" not in extra:
            return None
        self._geom_of[key] = len(self.geoms)
        self.geoms.append((shape, extra))
        return self._geom_of[key]

    def _mesh_shape(self, mesh, info):
        verts, polys = mesh.get("verts") or [], mesh.get("polys") or []
        if not verts:
            return None
        count = len(verts)
        numbers = mesh.get("material_indices") or [0] * len(polys)
        flat = mesh.get("sharp_face") or [0] * len(polys)
        shape = _Shape(verts, polys, [
            m * 2 + (0 if s else 1) for m, s in zip(numbers, flat)])
        if any("t" in self._look(m) for m in self._materials(info)):
            layers = mesh.get("uv_layers") or ()
            active = (mesh.get("active") or {}).get("render_uv")
            uv = next((u for n, u in layers if n == active),
                      layers[0][1] if layers else None)
            if uv and len(uv) == sum(map(len, polys)):
                shape.uvs, i = [], 0
                for p in polys:
                    shape.uvs.append(uv[i:i + len(p)])
                    i += len(p)
        good = [k for k, p in enumerate(polys) if len(p) > 2
                and min(p) >= 0 and max(p) < count]
        if len(good) != len(polys):
            shape.faces = [polys[k] for k in good]
            shape.tags = [shape.tags[k] for k in good]
            if shape.uvs:
                shape.uvs = [shape.uvs[k] for k in good]
        edges = mesh.get("edges") or {}
        shape.lines = [p for p in edges.get("loose") or () if max(p) < count]
        shape.sharp = {p for p, v in (edges.get("data") or {}).get(
            "crease_edge", {}).items() if v > 0.7}
        keys = {k["name"]: k for k in mesh.get("shape_keys") or ()}
        for key in keys.values():
            value = key.get("value") or 0.0
            if not value or key.get("mute"):
                continue
            base = dict((keys.get(key.get("relative")) or {}).get("points")
                        or ())
            for i, co in key.get("points") or ():
                if i < count:
                    rest, v = base.get(i, verts[i]), shape.verts[i]
                    shape.verts[i] = tuple([
                        v[a] + value * (co[a] - rest[a]) for a in (0, 1, 2)])
        return shape

    def _modified(self, shape, info, rig):
        """Apply the modifiers that shape an object the most."""
        for mod in info.get("modifiers") or ():
            kind, refs = mod.get("bpy_type"), mod.get("refs") or {}
            if dict(mod.get("fields") or ()).get("show_viewport") is False \
                    or kind in self.MINOR:
                continue
            done = {"MIRROR": self._mirror, "ARRAY": self._array,
                    "SOLIDIFY": self._solidify, "SCREW": self._screw,
                    "SUBSURF": self._subsurf}.get(kind)
            if kind == "ARMATURE" and rig and refs.get("object") == rig:
                continue  # done after the others
            if kind == "NODES" and "by angle" in str(
                    refs.get("node_group")).lower():
                continue
            if done is None or info["bpy_type"] == "FONT":
                self.note("Geometry Nodes" if kind == "NODES" else str(
                    kind).replace("_", " ").capitalize() + " modifiers",
                    info["name"])
            elif shape.faces or shape.lines:
                shape = done(shape, info, mod.get("props") or {}, refs)
        return shape

    def _seen_from(self, info, refs):
        """Matrix of the object a modifier refers to, in the space of this
        object; None if it refers to none."""
        other = next((n for n in refs.values() if n in self.objects), None)
        return _m4_mul(_m4_inv(self.world(info["name"])),
                       self.world(other)) if other else None

    def _mirror(self, shape, info, props, refs):
        flag = int_val(props.get("flag"))
        M = self._seen_from(info, refs) or _m4_identity()
        names = {}
        for b in {b for row in shape.weights or () for b, _w in row}:
            for a, c in ((".L", ".R"), (".l", ".r"), ("_L", "_R"),
                         ("_l", "_r"), ("Left", "Right"), ("left", "right")):
                for x, y in ((a, c), (c, a)):
                    if b.endswith(x) or (len(x) > 2 and x in b):
                        names[b] = b.replace(x, y)
        for axis in (0, 1, 2):
            if not flag & (8 << axis) or len(shape.faces) > self.max_faces:
                continue
            S = _m4_mul(_m4_scaled(M, [-1.0 if a == axis else 1.0
                                       for a in (0, 1, 2)]), _m4_inv(M))
            count = len(shape.verts)
            shape.copy(S, 1, names)
            if flag & 128:  # do not merge
                continue
            near = float(props.get("tolerance") or 0.001) * 2 + 1e-9
            same = {i + count: i for i in range(count) if math.dist(
                shape.verts[i], shape.verts[i + count]) <= near}
            if same:
                keep = [i for i in range(2 * count) if i not in same]
                new = {i: n for n, i in enumerate(keep)}
                new.update({i: new[k] for i, k in same.items()})
                shape.verts = [shape.verts[i] for i in keep]
                if shape.weights is not None:
                    shape.weights = [shape.weights[i] for i in keep]
                shape.faces = [[new[i] for i in f] for f in shape.faces]
                shape.lines = [(new[a], new[b]) for a, b in shape.lines]
                shape.sharp = {tuple(sorted((new[a], new[b])))
                               for a, b in shape.sharp}
        return shape

    def _array(self, shape, info, props, refs):
        kinds, step = int_val(props.get("offset_type")), [0.0, 0.0, 0.0]
        if kinds & 1:
            step = _v3(props.get("offset"), (0, 0, 0))
        if kinds & 2:
            for a, ratio in enumerate(_v3(props.get("scale"), (1, 0, 0))):
                values = [v[a] for v in shape.verts]
                step[a] += ratio * (max(values) - min(values))
        M, count = _m4_move(step), int_val(props.get("count"), 1)
        other = self._seen_from(info, {k: v for k, v in refs.items()
                                       if k.startswith("offset")})
        if kinds & 4 and other:
            M = _m4_mul(M, other)
        length, fit = math.dist(step, (0, 0, 0)), int_val(
            props.get("fit_type"))
        if fit == 1 and length > 1e-6:
            count = int(float(props.get("length") or 0) / length + 1e-3) + 1
        elif fit == 2:
            self.note("arrays along a curve", info["name"])
        shape.copy(M, min(count, 10000, max(1, self.max_faces // max(
            1, len(shape.faces)))) - 1)
        return shape

    def _solidify(self, shape, info, props, refs):
        if not shape.faces or len(shape.faces) > self.max_faces // 2:
            return shape
        thick = float(props.get("offset") or 0.0)
        side = float(props.get("offset_fac") or 0.0)
        normals, count = shape.normals(), len(shape.verts)
        verts, faces, tags = shape.verts, shape.faces, shape.tags
        shape.verts = [
            (v[0] + n[0] * h, v[1] + n[1] * h, v[2] + n[2] * h)
            for h in ((1 + side) / 2 * thick, -(1 - side) / 2 * thick)
            for v, n in zip(verts, normals)]
        border = {}
        for f, face in enumerate(faces):
            for k, i in enumerate(face):
                j = face[k - 1]
                if border.pop((i, j), None) is None:
                    border[j, i] = f, k
        uvs = shape.uvs
        shape.faces = faces + [[i + count for i in f[::-1]] for f in faces]
        shape.tags = tags * 2
        if uvs is not None:
            shape.uvs = uvs + [u[::-1] for u in uvs]
        if int_val(props.get("flag"), 1) & 1:
            for (a, b), (f, k) in border.items():
                shape.faces.append([b, a, a + count, b + count])
                shape.tags.append(tags[f] & ~1)
                if uvs is not None:
                    u, v = uvs[f][k - 1], uvs[f][k]
                    shape.uvs.append([v, u, u, v])
        if shape.weights is not None:
            shape.weights = shape.weights * 2
        return shape

    def _screw(self, shape, info, props, refs):
        axis = min(2, max(0, int_val(props.get("axis"), 2)))
        steps = max(1, min(int_val(props.get("steps"), 16), 512))
        angle = float(props.get("angle") or 0.0)
        rise = float(props.get("screw_ofs") or 0.0)
        turns = max(1, min(int_val(props.get("iter"), 1), 64))
        M = self._seen_from(info, refs) or _m4_identity()
        edges = shape.lines or list({
            (min(p), max(p)) for f in shape.faces
            for p in zip(f, list(f[1:]) + list(f[:1]))})
        if len(edges) * steps * turns > self.max_faces:
            return shape
        near = {}
        for e, pair in enumerate(edges):
            for i in pair:
                near.setdefault(i, []).append(e)
        used, line = set(), []  # one direction for all edges of a line
        for i in sorted(near, key=lambda i: len(near[i]) != 1):
            for _ in near[i]:
                j = i
                while True:
                    e = next((e for e in near[j] if e not in used), None)
                    if e is None:
                        break
                    used.add(e)
                    a, b = edges[e]
                    line.append((j, b if a == j else a))
                    j = line[-1][1]
        closed = not rise and abs(abs(angle) - 2 * math.pi) < 1e-4
        rows = steps if closed else steps * turns + 1
        new, count, back = _Shape(), len(shape.verts), _m4_inv(M)
        for r in range(rows):
            shift = [rise * r / steps if a == axis else 0.0 for a in (0, 1, 2)]
            T = _m4_mul(M, _m4_mul(_m4_mul(_m4_move(shift), _rot_axis_mat(
                axis, angle * r / steps)), back))
            new.verts += [_m4_apply(T, v) for v in shape.verts]
        for r in range(rows if closed else rows - 1):
            a, b = r * count, (r + 1) % rows * count
            new.faces += [[i + a, j + a, j + b, i + b] for i, j in line]
        smooth = int(bool(int_val(props.get("flag")) & 32))
        new.tags = [(shape.tags[0] & ~1 if shape.tags else 0)
                    | smooth] * len(new.faces)
        return new

    def _subsurf(self, shape, info, props, refs):
        for _ in range(max(0, min(6, int_val(props.get("levels"), 1)))):
            if sum(map(len, shape.faces)) > min(150000, self.max_faces):
                break
            shape = _subdivide(shape, int_val(props.get("subdivType")) == 1)
        return shape

    # -- Curves, surfaces, metaballs, texts --------------------------------
    @staticmethod
    def _spline_points(spline, props):
        """Points of a spline: [(position, radius, tilt)], cyclic."""
        pts, cyclic = spline["points"], bool(spline["flagu"] & 1)
        steps = max(1, min(64, int_val(dict(spline["fields"]).get(
            "resolution_u"), int_val(props.get("resolu"), 12))))
        rt = [(1.0 if p.get("radius") is None else p["radius"],
               p.get("tilt") or 0.0) for p in pts]
        if spline["kind"] == "NURBS":
            co = [p["co"] for p in pts]
            return [(_nurbs_point(co, row),
                     sum(rt[i][0] * w for i, w in row),
                     sum(rt[i][1] * w for i, w in row))
                    for row in _nurbs_weights(
                        len(pts), spline["orderu"], spline["flagu"],
                        steps)], cyclic
        if spline["kind"] != "BEZIER":
            return [(tuple(p["co"][:3]), *q) for p, q in zip(pts, rt)], cyclic
        out = []
        for k, p in enumerate(pts):
            if k == len(pts) - 1 and not cyclic:
                out.append((tuple(p["co"]), *rt[k]))
                break
            q, s = pts[(k + 1) % len(pts)], rt[(k + 1) % len(pts)]
            # two "Vector" handles make a straight line
            n = 1 if p["h2"] == 2 and q["h1"] == 2 else steps
            for t in (i / n for i in range(n)):
                u = 1.0 - t
                f = (u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t)
                out.append((tuple(
                    p["co"][a] * f[0] + p["hr"][a] * f[1] + q["hl"][a] * f[2]
                    + q["co"][a] * f[3] for a in (0, 1, 2)),
                    rt[k][0] * u + s[0] * t, rt[k][1] * u + s[1] * t))
        return out, cyclic

    def _profile(self, curve, filled):
        """Cross-section of a curve: [(sideways, up)], closed."""
        props = curve["props"]
        depth = float(props.get("ext2") or 0)
        high = float(props.get("ext1") or 0)
        other = dict(curve["fields"]).get("bevel_object")
        other = self.objects.get(getattr(other, "name", None)) or {}
        shape = self.exp.curves.get(other.get("data_name"))
        if shape and shape["splines"] and shape is not curve:
            pts, closed = self._spline_points(shape["splines"][0],
                                              shape["props"])
            scale = _v3(other.get("scale"), (1, 1, 1))
            return [(p[0] * scale[0], p[1] * scale[1])
                    for p, _r, _t in pts], closed
        if depth <= 0:
            return ([(0.0, -high), (0.0, high)] if high > 0 else []), False
        half = 2 + min(32, int_val(props.get("bevresol"), 4))
        arc = [(depth * math.sin(math.pi / 2 * k / half),
                depth * math.cos(math.pi / 2 * k / half))
               for k in range(half + 1)]
        right = [(x, y + high) for x, y in arc] + [
            (x, -y - high) for x, y in arc[::-1]][0 if high else 1:]
        if filled:
            return right, False
        return right + [(-x, y) for x, y in right[::-1]][1:-1], True

    def _curve_shape(self, info, curve):
        props = curve["props"]
        flag = int_val(props.get("flag"))
        flat = not flag & 1
        filled = flat and flag & 6
        profile, closed = self._profile(curve, filled)
        lines, shape = [], _Shape()
        for spline in curve["splines"]:
            pts, cyclic = self._spline_points(spline, props)
            if flat:
                pts = [((p[0], p[1], 0.0), r, t) for p, r, t in pts]
            pts = [p for k, p in enumerate(pts)
                   if k == 0 or math.dist(p[0], pts[k - 1][0]) > 1e-7]
            if len(pts) > 1:
                lines.append((int_val(spline.get("mat_nr")) * 2 + 1, pts,
                              cyclic, [p[0] for p in pts]))
        outlines = [li[3] for li in lines if filled and li[2]]
        if sum(map(len, outlines)) > 8000:
            self.note("the area of very detailed curves", info["name"])
            outlines = []
        depths = dict(zip(map(id, outlines), _depths(outlines)))
        for tag, pts, cyclic, line in lines:
            if profile:
                # the bevel goes outwards, in holes inwards
                side = -1.0 if filled and cyclic and (_area(line) < 0) != bool(
                    depths.get(id(line), 0) % 2) else 1.0
                self._tube(shape, pts, cyclic, profile, closed, tag,
                           flag & 16384, flat, side)
            elif id(line) not in depths:
                base = len(shape.verts)
                shape.verts += line
                shape.lines += [(base + k, base + k + 1)
                                for k in range(len(line) - 1)]
                if cyclic:
                    shape.lines.append((base + len(line) - 1, base))
        high = float(props.get("ext1") or 0) + float(props.get("ext2") or 0)
        sides = [z for bit, z in ((2, high), (4, -high)) if flag & bit]
        for tag in {li[0] for li in lines}:
            loops = [li[3] for li in lines
                     if li[0] == tag and id(li[3]) in depths]
            for area in _fill_outlines(loops):
                for z in sides if high else sides[:1]:
                    shape.add([(p[0], p[1], z) for p in area],
                              [list(range(len(area)))], tag & ~1)
        if dict(curve["fields"]).get("taper_object"):
            self.note("tapered curves", info["name"])
        return shape

    @staticmethod
    def _tube(shape, pts, cyclic, profile, closed, tag, caps, flat, side):
        """Sweep the profile along a line."""
        n, m = len(pts), len(profile)
        line = [p[0] for p in pts]
        ways = [_unit(_sub(line[(k + 1) % n], line[k]), None)
                for k in range(n)]
        if not cyclic or ways[-1] is None:
            ways[-1] = ways[-2]
        tangents = [_unit([a + b for a, b in zip(
            ways[k - 1] if k or cyclic else ways[k], ways[k])], ways[k])
            for k in range(n)]

        def turned(v, a, b):
            """The vector v after the turn from direction a to b."""
            axis = _cross(a, b)
            if not any(axis):
                return v
            return _m4_apply(_axisangle_mat(axis, math.atan2(
                math.sqrt(_dot(axis, axis)), _dot(a, b))), v)
        first = tangents[0]
        ups = [_unit(_cross(_cross(first, (0.0, 0.0, 1.0)), first),
                     (0.0, 1.0, 0.0))]
        for k in range(1, n):
            ups.append(ups[0] if flat else turned(
                ups[-1], tangents[k - 1], tangents[k]))
        twist = 0.0
        if cyclic and not flat:  # close the ring without a jump
            end = turned(ups[-1], tangents[-1], first)
            twist = math.atan2(_dot(_cross(end, ups[0]), first),
                               _dot(end, ups[0]))
        verts, faces = [], []
        for k, (p, radius, tilt) in enumerate(pts):
            t, u = tangents[k], ups[k]
            if twist or tilt:
                u = _m4_apply(_axisangle_mat(t, twist * k / n + tilt), u)
            s = _cross(t, u)
            for x, y in profile:
                x, y = x * radius * side, y * radius
                verts.append((p[0] + s[0] * x + u[0] * y,
                              p[1] + s[1] * x + u[1] * y,
                              p[2] + s[2] * x + u[2] * y))
        for k in range(n if cyclic else n - 1):
            a, b = k * m, (k + 1) % n * m
            for j in range(m if closed else m - 1):
                i = (j + 1) % m
                faces.append([a + j, a + i, b + i, b + j])
        shape.add(verts, faces, tag)
        if closed and caps and not cyclic:
            shape.add(verts[:m], [list(range(m))], tag & ~1)
            shape.add(verts[-m:], [list(range(m))], tag & ~1)

    def _surface_shape(self, info, curve):
        shape = _Shape()
        for spline in curve["splines"]:
            nu, nv = spline["pntsu"], spline["pntsv"]
            points = [p["co"] for p in spline["points"]]
            fields = dict(spline["fields"])
            if nv < 2 or nu < 2 or len(points) < nu * nv:
                line = self._spline_points(spline, curve["props"])[0]
                base = len(shape.verts)
                shape.verts += [p[0] for p in line]
                shape.lines += [(base + k, base + k + 1)
                                for k in range(len(line) - 1)]
                continue
            rows = _nurbs_weights(nu, spline["orderu"], spline["flagu"],
                                  int_val(fields.get("resolution_u"), 4))
            cols = _nurbs_weights(nv, spline["orderv"], spline["flagv"],
                                  int_val(fields.get("resolution_v"), 4))
            verts = [_nurbs_point(points, [
                (i + j * nu, a * b) for j, b in col for i, a in row])
                for col in cols for row in rows]
            n, m = len(rows), len(cols)
            shape.add(verts, [
                [j * n + i, j * n + (i + 1) % n,
                 (j + 1) % m * n + (i + 1) % n, (j + 1) % m * n + i]
                for j in range(m if spline["flagv"] & 1 else m - 1)
                for i in range(n if spline["flagu"] & 1 else n - 1)],
                int_val(spline.get("mat_nr")) * 2 + 1)
        return shape

    def _balls(self, info):
        """Elements of the metaballs that form one surface with an object:
        those with the same name in front of the number. The surface belongs
        to the first of them."""
        base = info["name"].split(".")[0]
        family = [o for o in self.objects.values() if o["bpy_type"] == "META"
                  and o["name"].split(".")[0] == base]
        if info is not min(family, key=lambda o: (len(o["name"]), o["name"])):
            return [], 0.0
        balls, limit = [], 0.6
        back = _m4_inv(self.world(info["name"]))
        for ob in family:
            data = self.exp.simple_data.get(("META", ob["data_name"])) or {}
            if ob is info:
                limit = float((data.get("props") or {}).get("thresh") or 0.6)
            T = _m4_mul(back, self.world(ob["name"]))
            for element in data.get("elements") or ():
                e = dict(element)
                if e.get("hide"):
                    continue
                M = _m4_mul(T, _m4_mul(_m4_move(e.get("co") or (0, 0, 0)),
                                       _quat_mat(e.get("rotation")
                                                 or (1, 0, 0, 0))))
                kind = e.get("type", "BALL")
                size = [float(e.get("size_" + c, 1.0)) for c in "xyz"]
                used = {"CAPSULE": 1, "PLANE": 2, "CUBE": 3}.get(kind, 0)
                balls.append((
                    _m4_inv(M), M, float(e.get("radius", 1.0)) or 1.0,
                    [s if a < used else 0.0 for a, s in enumerate(size)],
                    [s or 1.0 for s in size] if kind == "ELLIPSOID"
                    else [1.0] * 3,
                    float(e.get("stiffness", 2.0))
                    * (-1 if e.get("use_negative") else 1)))
        return balls, limit

    def _meta_shape(self, info):
        balls, limit = self._balls(info)
        low, high = [1e30] * 3, [-1e30] * 3
        for _i, M, radius, half, stretch, strength in balls:
            for a in (0, 1, 2) if strength > 0 else ():
                reach = sum(abs(M[a][b]) * (radius * stretch[b] + half[b])
                            for b in (0, 1, 2))
                low[a] = min(low[a], M[a][3] - reach)
                high[a] = max(high[a], M[a][3] + reach)
        if low[0] > high[0]:
            return None

        def field(p):
            total = -limit
            for inverse, _M, radius, half, stretch, strength in balls:
                q = _m4_apply(inverse, p)
                d = 1.0
                for a in (0, 1, 2):
                    x = max(0.0, abs(q[a]) - half[a]) / stretch[a] / radius
                    d -= x * x
                if d > 0:
                    total += d * d * d * strength
            return total
        cell = max(h - lo for h, lo in zip(high, low)) / 34 or 1.0
        n = [int((h - lo) / cell) + 3 for h, lo in zip(high, low)]
        start = [lo - cell for lo in low]
        grid = {(x, y, z): field((start[0] + x * cell, start[1] + y * cell,
                                  start[2] + z * cell))
                for x in range(n[0]) for y in range(n[1])
                for z in range(n[2])}
        # one vertex per cell on the surface, one face per edge through it
        shape, at = _Shape(), {}
        corners = [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
        pairs = [(a, b) for a in corners for b in corners
                 if a < b and sum(i != j for i, j in zip(a, b)) == 1]
        for x, y, z in grid:
            if x == n[0] - 1 or y == n[1] - 1 or z == n[2] - 1:
                continue
            v = {c: grid[x + c[0], y + c[1], z + c[2]] for c in corners}
            hits = []
            for a, b in pairs:
                if (v[a] > 0) != (v[b] > 0):
                    t = v[a] / (v[a] - v[b])
                    hits.append([i + (j - i) * t for i, j in zip(a, b)])
            if hits:
                at[x, y, z] = len(shape.verts)
                shape.verts.append(tuple(
                    start[a] + cell * (g + sum(h[a] for h in hits)
                                       / len(hits))
                    for a, g in enumerate((x, y, z))))
        axes = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
        for x, y, z in at:
            for a in (0, 1, 2):
                s, b, c = axes[a], axes[a - 2], axes[a - 1]
                inner = grid[x, y, z] > 0
                if inner == (grid[x + s[0], y + s[1], z + s[2]] > 0):
                    continue
                face = [at.get((x - i * b[0] - j * c[0],
                                y - i * b[1] - j * c[1],
                                z - i * b[2] - j * c[2]))
                        for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
                if None not in face:
                    shape.faces.append(face if inner else face[::-1])
                    shape.tags.append(1)
        return shape

    @staticmethod
    def _text(curve):
        """A text is drawn by the browser with its own font."""
        props, fields = curve["props"], dict(curve["fields"])
        return {"s": (curve.get("body") or "")[:20000],
                "size": float(props.get("fsize") or 1.0),
                "ax": fields.get("align_x", "LEFT"),
                "ay": fields.get("align_y", "TOP_BASELINE"),
                "line": float(props.get("linedist") or 1.0),
                "gap": float(props.get("spacing") or 1.0),
                "x": float(props.get("xof") or 0.0),
                "y": float(props.get("yof") or 0.0),
                "box": list((curve.get("boxes") or [(0, 0, 0, 0)])[0])}

    # -- Materials ---------------------------------------------------------
    def _materials(self, info):
        """Names of the materials in the slots of an object."""
        name = info.get("data_name")
        data = (self.exp.meshes.get(name) if info["bpy_type"] == "MESH" else
                self.exp.simple_data.get(("META", name))
                if info["bpy_type"] == "META" else
                self.exp.curves.get(name)) or {}
        names = list(data.get("materials") or ())
        own = info.get("materials_obj") or ()
        for i, on_object in enumerate(info.get("material_links") or ()):
            if on_object and i < len(own):
                names += [None] * (i + 1 - len(names))
                names[i] = own[i]
        return names or [None]

    def _look(self, name):
        """Surface of a material: c color (linear), a opacity, m metallic,
        r roughness, e glow; t number of the image, s its scale."""
        if name in self._look_of:
            return self.looks[self._look_of[name]]
        look = {"c": [0.8, 0.8, 0.8], "a": 1.0, "m": 0.0, "r": 0.5, "e": 0.0}
        info = self.exp.materials.get(name)
        if info:
            try:
                self._read_look(info, look)
            except (KeyError, IndexError, TypeError, ValueError):
                pass  # unusual node tree: keep the plain color
        for k, v in look.items():
            look[k] = [round(x, 4) for x in v] if isinstance(v, list) else (
                round(v, 4) if isinstance(v, float) else v)
        self._look_of[name] = len(self.looks)
        self.looks.append(look)
        return look

    def _read_look(self, info, look):
        if info.get("diffuse_color"):
            look["c"] = [float(v) for v in info["diffuse_color"][:3]]
        tree = info.get("nodetree") or {}
        nodes = {n["name"]: n for n in tree.get("nodes") or ()}
        if info.get("use_nodes") is False or not nodes:
            return
        links = {}
        for a, _i, b, j in tree.get("links") or ():
            links[b, j] = nodes.get(a)

        def source(node, *names):
            """(value, linked node) of the first input with such a name."""
            for i, sock in enumerate(node["inputs"]):
                if sock["name"] in names:
                    return sock.get("default"), links.get((node["name"], i))
            return None, None

        def number(node, default, *names):
            value, linked = source(node, *names)
            return default if linked or value is None else float(value)

        def color(value, node, depth=0):
            """Mean color of what is connected to an input."""
            if node is None or depth > 12:
                return [float(v) for v in value[:3]] if isinstance(
                    value, (tuple, list)) else [float(value or 0.0)] * 3
            kind, fields = node["idname"], dict(node["fields"])
            if kind == "ShaderNodeTexImage":
                image = self._image(getattr(fields.get("image"), "name", None))
                if image is not None and "t" not in look:
                    look["t"] = image
                    vector = source(node, "Vector")[1]
                    if vector and vector["idname"] == "ShaderNodeMapping":
                        look["s"] = [float(v) for v in source(
                            vector, "Scale")[0][:2]]
                return [1.0, 1.0, 1.0] if image is not None else [0.5] * 3
            if kind.startswith("ShaderNodeTex"):
                self.note("patterns of procedural textures", info["name"])
            if kind == "ShaderNodeRGB":
                return [float(v) for v in node["outputs"][0]["default"][:3]]
            if kind == "ShaderNodeValToRGB" and node.get("ramp"):
                found = [s[1] for s in node["ramp"]["stops"]]
            else:
                found = [color(sock.get("default"),
                               links.get((node["name"], i)), depth + 1)
                         for i, sock in enumerate(node["inputs"])
                         if sock.get("type") == 2]
            if not found:
                return [0.5, 0.5, 0.5]
            if fields.get("blend_type") == "MULTIPLY":
                return [math.prod(f[a] for f in found) for a in (0, 1, 2)]
            return [sum(f[a] for f in found) / len(found) for a in (0, 1, 2)]

        def shade(node, depth=0):
            """[color, opacity, metallic, roughness, glow] of a shader."""
            kind = node["idname"] if node else ""
            if depth > 12 or not node:
                return [[0.0] * 3, 1.0, 0.0, 0.5, 0.0]
            if kind in ("ShaderNodeMixShader", "ShaderNodeAddShader"):
                parts = [shade(links.get((node["name"], i)), depth + 1)
                         for i, sock in enumerate(node["inputs"])
                         if sock["name"] == "Shader"]
                f = number(node, 0.5, "Fac", "Factor")
                if kind == "ShaderNodeAddShader":
                    f = 0.5
                (c, *x), (d, *y) = parts[:2]
                return [[p * (1 - f) + q * f for p, q in zip(c, d)],
                        *(p * (1 - f) + q * f for p, q in zip(x, y))]
            rough = number(node, 0.5, "Roughness")
            if kind == "ShaderNodeBsdfPrincipled":
                c = color(*source(node, "Base Color"))
                a = number(node, 1.0, "Alpha") * (1.0 - 0.7 * number(
                    node, 0.0, "Transmission Weight", "Transmission"))
                glow = min(1.0, number(node, 0.0, "Emission Strength"))
                e = color(*source(node, "Emission Color", "Emission"))
                if glow > 0 and max(e) > 0:
                    c = [p * (1 - glow) + q * glow for p, q in zip(c, e)]
                else:
                    glow = 0.0
                return [c, a, number(node, 0.5, "Metallic"), rough, glow]
            if source(node, "Color") == (None, None):  # groups and others
                return [look["c"], 1.0, 0.0, 0.5, 0.0]
            c = color(*source(node, "Color"))
            if kind == "ShaderNodeEmission":
                return [c, 1.0, 0.0, 0.5, 1.0]
            return [c, {"ShaderNodeBsdfTransparent": 0.0,
                        "ShaderNodeBsdfGlass": 0.35,
                        "ShaderNodeBsdfRefraction": 0.35}.get(kind, 1.0),
                    float(kind in ("ShaderNodeBsdfGlossy",
                                   "ShaderNodeBsdfAnisotropic",
                                   "ShaderNodeBsdfMetallic")), rough, 0.0]
        out = [n for n in nodes.values()
               if n["idname"] == "ShaderNodeOutputMaterial"]
        out.sort(key=lambda n: not dict(n["fields"]).get("is_active_output"))
        shader = source(out[0], "Surface")[1] if out else None
        if shader:
            look["c"], look["a"], look["m"], look["r"], look["e"] = shade(
                shader)

    def _image(self, name):
        """Number of an image that the browser can show."""
        if name not in self._image_of:
            self._image_of[name] = None
            data = (self.exp.images.get(name) or {}).get("packed") or b""
            kind = ("png" if data[:4] == b"\x89PNG" else
                    "jpeg" if data[:2] == b"\xff\xd8" else
                    "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP"
                    else "bmp" if data[:2] == b"BM" else None)
            if kind and len(data) + sum(map(len, self.images)) < 60000000:
                self._image_of[name] = len(self.images)
                self.images.append(f"data:image/{kind};base64,"
                                   + base64.b64encode(data).decode("ascii"))
            elif name:
                self.note("images that are not packed into the file or not "
                          "in PNG, JPEG or WebP format", name)
        return self._image_of[name]

    # -- Result ------------------------------------------------------------
    def _add(self, name, chain):
        """Add an object; chain: the collection instances around it."""
        info = self.objects.get(name)
        if info is None or len(chain) > 8 or len(self.items) >= self.MAX_ITEMS:
            return
        fields = dict(info.get("fields") or ())
        kind = fields.get("instance_type")
        group = getattr(fields.get("instance_collection"), "name", None)
        if kind == "COLLECTION" and group in self.exp.collections:
            shift = dict(self.exp.collections[group]["fields"]).get(
                "instance_offset") or (0, 0, 0)
            inner, todo, done = {}, [group], set()
            while todo:
                col = todo.pop()
                if col in self.exp.collections and col not in done:
                    done.add(col)
                    inner.update(dict.fromkeys(
                        self.exp.collections[col]["objects"]))
                    todo += self.exp.collections[col]["children"]
            for child in inner:
                if not self.objects.get(child, {}).get("hide_viewport"):
                    self._add(child, chain + ((name, tuple(
                        -float(v) for v in shift)),))
        elif kind in ("VERTS", "FACES"):
            self.note("copies on vertices or faces", name)
        try:
            geom = self.geometry(info)
        except Exception:  # broken data must not hide all other objects
            self.note("objects that could not be shown", name)
            return
        if geom is None:
            return
        if info.get("constraints"):
            self.note("constraints of objects", name)
        names = self._materials(info)
        for material in names:
            self._look(material)
        item = {"n": name, "g": geom, "l": [self._look_of[m] for m in names]}
        if fields.get("display_type") in ("WIRE", "BOUNDS"):
            item["w"] = 1
        self.items.append((item, chain))

    def _place(self, name, chain, frame):
        M = self.world(name, frame)
        for outer, shift in reversed(chain):
            M = _m4_mul(self.world(outer, frame),
                        _m4_mul(_m4_move(shift), M))
        return M

    def build(self):
        first = int_val(self.scene.get("frame_start"), 1)
        last = max(first, int_val(self.scene.get("frame_end"), 250))
        step = max(1, math.ceil((last - first) / 240))
        if any(self._moves(n) or self._pose_moves(n) for n in self.objects):
            self.frames = list(range(first, last + 1, step))
        for name in self._visible():
            self._add(name, ())
        if not self.items:
            return None
        total = sum(len(s.faces) for s, _e in self.geoms)
        geoms, moved = [], array("f")
        for shape, extra in self.geoms:
            goal = max(2000, len(shape.faces) * self.max_faces // max(1, total))
            if total > self.max_faces and "bones" not in extra \
                    and len(shape.faces) > goal:
                self.note("some faces", "very detailed meshes")
                shape = _thinned(shape, goal)
            geoms.append({**self._pack(shape), **extra})
        for item, chain in self.items:
            if len(self.frames) > 1 and (self._moves(item["n"]) or any(
                    self._moves(n) for n, _s in chain)):
                item["a"] = len(moved) // (12 * len(self.frames))
                for frame in self.frames:
                    for row in self._place(item["n"], chain, frame)[:3]:
                        moved.extend(row)
            item["m"] = [float(f"{v:.7g}") for row in self._place(
                item["n"], chain, None)[:3] for v in row]
            if chain:
                item["of"] = chain[0][0]
        anim = None
        if moved or any("bones" in g for g in geoms):
            anim = {"start": first, "step": step, "count": len(self.frames),
                    "now": int_val(self.scene.get("frame_current"), 1),
                    "fps": float(self.scene.get("fps") or 24)
                    / float(self.scene.get("fps_base") or 1.0),
                    "m": _packed(moved)}
        return {"geoms": geoms, "looks": self.looks, "images": self.images,
                "items": [item for item, _c in self.items], "anim": anim,
                "camera": self._camera(), "faces": total,
                "vertices": sum(len(s.verts) for s, _e in self.geoms),
                "notes": [f"{what} ({_some(list(names), 3)})"
                          for what, names in self.notes.items()]}

    @staticmethod
    def _pack(shape):
        """Arrays for the browser, as little as possible."""
        out = {"co": _packed(array("f", (c for v in shape.verts
                                         for c in v[:3])))}
        if shape.faces:
            sizes = list(map(len, shape.faces))
            out["loops"] = _packed(array("I", (
                i for f in shape.faces for i in f)))
            out["count"], out["size"] = len(sizes), sizes[0]
            if min(sizes) != max(sizes):
                out["sizes"] = _packed(array("I", sizes))
            out["tag"] = shape.tags[0]
            if min(shape.tags) != max(shape.tags):
                out["tags"] = _packed(array("H", (
                    min(max(t, 0), 65535) for t in shape.tags)))
        if shape.uvs is not None:
            out["uv"] = _packed(array("f", (
                c for face in shape.uvs for uv in face for c in uv[:2])))
        if shape.lines:
            out["lines"] = _packed(array("I", (
                i for pair in shape.lines for i in pair)))
        return out

    def _camera(self):
        info = self.objects.get(self.scene.get("camera"))
        cam = self.exp.cameras.get((info or {}).get("data_name"))
        if not cam:
            return None
        p = cam["props"]
        w = float(self.scene.get("res_x") or 16)
        h = float(self.scene.get("res_y") or 9)
        fit = int_val(p.get("sensor_fit"))
        sensor = float((p.get("sensor_y") if fit == 2
                        else p.get("sensor_x")) or 36)
        # the angle belongs to this multiple of the image width
        full = {1: 1.0, 2: h / w}.get(fit, max(w, h) / w)
        return {"m": [v for r in self.world(info["name"])[:3] for v in r],
                "aspect": w / h, "ortho": int_val(p.get("type")) == 1,
                "scale": float(p.get("ortho_scale") or 6) / full,
                "tan": sensor / (2 * float(p.get("lens") or 50)) / full}


def _packed(values):
    if sys.byteorder == "big":
        values.byteswap()
    return base64.b64encode(values.tobytes()).decode("ascii")


def scene_preview(exp):
    """Data for the 3D viewer, None if there is nothing to show."""
    try:
        preview = ScenePreview(exp)
        scene = preview.build()
        if scene is None and preview.notes:
            exp.warn("The 3D preview has nothing to show, the script is not "
                     "affected. Left out: " + ", ".join(preview.notes))
        return scene
    except Exception as e:
        exp.warn(f"The 3D preview could not be made: {e}")
        return None


def analyze_blend(data, filename="scene.blend"):
    """Look into a .blend: version, number of objects, meshes, materials,
    vertices and polygons, images (with the size of packed files), animation
    and the 3D preview. The UI uses it to preset the options."""
    with _NoGC():
        return _analyze_blend(data, filename)


def _analyze_blend(data, filename):
    exp = BlendExporter(data, filename=filename, options={})
    exp.extract_all()
    images = [{"name": i["name"], "packed": i.get("packed") is not None,
               "size": len(i.get("packed") or b"")}
              for i in exp.images.values()]
    result = {
        "version": exp.version_str,
        "file_size": len(data),
        "objects": len(exp.objects_info),
        "meshes": len(exp.meshes),
        "materials": len(exp.materials),
        "vertices": exp.total_verts,
        "polygons": exp.total_polys,
        "images": images,
        "images_count": len(images),
        "images_packed": sum(i["packed"] for i in images),
        "images_packed_size": sum(i["size"] for i in images),
        "has_animation": bool(exp.actions) or any(
            o.get("drivers") for o in exp.objects_info),
        "actions": len(exp.actions),
        "curves": len(exp.curves),
        "texts": len(exp.texts),
        "scene_preview": scene_preview(exp),
        "warnings": exp.warnings[:50],
    }
    # parts missing in the preview because they could not be read
    result["unreadable"] = sum("could not be" in w for w in exp.warnings)
    return result


def export_blend_to_code(data, filename="scene.blend", options=None, progress=None):
    """Main entry: bytes -> (code, stats)"""
    with _NoGC():
        return _export_blend_to_code(data, filename, options, progress)


def _export_blend_to_code(data, filename, options, progress):
    _opts = dict(options or {})
    try:
        _mb = int(_opts.get("max_output_mb", 25) or 0)
    except Exception:
        _mb = 25
    _limit_bytes = int(_mb * 1000000 * 0.98) if _mb > 0 else None
    _attempts = [1]  # number of times the code was written

    def _emit(pct, label):
        if progress is not None:
            if pct < 100 and _attempts[0] > 1:
                pct = 60 + pct * 35 // 100
            progress(pct, label)

    exp = BlendExporter(data, filename=filename, options=_opts)
    exp._progress_cb = _emit
    _emit(3, "Reading file")
    exp.extract_all()
    code = exp.generate_code()
    _nbytes = len(code.encode("utf-8", "surrogatepass"))
    _dropped = []
    _target = 0
    _droppable = [("embed_images", "embedded images"),
                  ("include_animation", "animation"),
                  ("include_nodes", "shader nodes"),
                  ("include_texts", "text blocks")]
    while _limit_bytes and _nbytes > _limit_bytes and _attempts[0] < 8:
        # Everything is in memory: reduce the meshes or leave something out,
        # then only write the code again.
        _mesh, _verts = exp.mesh_code_size, exp.total_verts
        _room = _limit_bytes - (_nbytes - _mesh)
        _goal = int(_verts * 0.96 * _room / _mesh) if _mesh else 0
        if _verts and _goal >= max(1000, _verts // 50):
            _target = _goal
            exp.reduce_meshes(_target)
        else:
            _key = next((k for k in _droppable if _opts.get(k[0], True)), None)
            if _key is not None:
                exp.drop(_key[0])
                _opts[_key[0]] = False
                _dropped.append(_key[1])
            elif _verts > 1000:
                _target = max(1000, min(_goal, _verts // 2))
                exp.reduce_meshes(_target)
            else:
                break
        _attempts[0] += 1
        code = exp.generate_code()
        _nbytes = len(code.encode("utf-8", "surrogatepass"))
    st = exp.stats()
    if _opts.get("preview") and (st["reduced"] or st["truncated"]):
        # the browser shows what is left of the reduced meshes
        _emit(90, "Preparing preview")
        st["scene_preview"] = scene_preview(exp)
    st["code_chars"] = len(code)
    st["warnings"] = list(exp.warnings)
    st["output_bytes"] = _nbytes
    st["output_capped"] = _attempts[0] > 1
    st["output_limit_mb"] = _mb if _limit_bytes else 0
    st["output_attempts"] = _attempts[0]
    st["output_dropped"] = list(_dropped)
    if _attempts[0] > 1:
        _wtxt = f"Output limited to {_mb} MB"
        if _target:
            _wtxt += f": meshes reduced to {exp.total_verts} vertices"
        if _dropped:
            _wtxt += f"; dropped to fit: {', '.join(_dropped)}"
        _wtxt += f" (final size {_nbytes} bytes)."
        if _limit_bytes and _nbytes > _limit_bytes:
            _wtxt += " NOTE: the output is still above the limit. Try the scope 'Compact'."
        st["warnings"] = [_wtxt] + st["warnings"]
    _emit(100, "Done")
    return code, st


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def _arguments():
    def count(text):
        value = int(text)
        if value < 0:
            raise ValueError
        return value
    count.__name__ = "number"

    p = argparse.ArgumentParser(
        prog="main.py",
        description="Convert a .blend file into Blender Python code. "
                    "Without a file, start the web interface.")
    p.add_argument("target", nargs="?", metavar="FILE.blend | PORT",
                   help="file to convert, or the port of the web interface "
                        "(default: $PORT or 8000)")
    p.add_argument("-v", "--version", action="version",
                   version=f"Blend -> Code {__version__}")
    g = p.add_argument_group("conversion")
    g.add_argument("-o", "--out", metavar="FILE",
                   help="write to this file instead of the standard output")
    g.add_argument("--info", action="store_true",
                   help="print an analysis of the file as JSON, no code")
    g.add_argument("--compact", "--kompakt", action="store_true",
                   help="about 6,000 vertices, geometry packed: shortest code")
    g.add_argument("--reconstruct", "--rekonstruktiv", action="store_true",
                   help="write cubes, spheres ... as primitives")
    g.add_argument("--target-verts", type=count, default=0, metavar="N",
                   help="vertex budget of the whole file (0 = no budget)")
    g.add_argument("--weld", action="store_true",
                   help="merge duplicate vertices")
    g.add_argument("--no-auto-reduce", "--ohne-auto-reduce",
                   action="store_true",
                   help="cut meshes off at the budget instead of reducing all")
    g.add_argument("--no-uvs", "--ohne-uvs", action="store_true",
                   help="leave out UV maps")
    g.add_argument("--no-images", "--ohne-bilder", action="store_true",
                   help="do not embed packed images")
    g.add_argument("--no-comments", "--ohne-kommentare", action="store_true",
                   help="leave out comments")
    g.add_argument("--save-blend", action="store_true",
                   help="the generated code also saves NAME_rebuilt.blend")
    g.add_argument("--max-output-mb", type=count, default=25, metavar="N",
                   help="reduce the scene until the code fits "
                        "(default: 25, 0 = no limit)")
    g.add_argument("--jobs", type=count, metavar="N",
                   help="worker processes (0 = none, default: all cores)")
    g = p.add_argument_group("web interface")
    g.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default: 127.0.0.1, this "
                        "computer only; 0.0.0.0 = reachable from the network)")
    g.add_argument("--no-browser", "--no-open", action="store_true",
                   help="do not open the browser")
    g.add_argument("--browser", "--open", action="store_true",
                   help=argparse.SUPPRESS)  # the default
    g.add_argument("--install-zstandard", action="store_true",
                   help="install the optional package 'zstandard' with pip "
                        "(reads compressed files faster)")
    g = p.add_argument_group("system check")
    g.add_argument("--benchmark", nargs="?", const="", metavar="REPORT.txt",
                   help="measure the speed of this computer")
    return p


def _main(args):
    path, out_path = args.target, args.out
    if out_path and os.path.exists(out_path) and os.path.exists(path) and \
            os.path.samefile(path, out_path):
        print("ERROR: the output would overwrite the input file",
              file=sys.stderr)
        return 1
    # Code and JSON are always UTF-8, also with a different locale
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        with open(path, "rb") as _fh:
            data = _fh.read()
    except OSError as e:
        print(f"ERROR: cannot read '{path}': {e.strerror or e}", file=sys.stderr)
        return 1
    try:
        return _convert_file(args, path, out_path, data)
    except BlendExportError as e:
        print(f"ERROR: {e}", file=sys.stderr)
    except BrokenPipeError:  # e.g. "| head"
        sys.stdout = open(os.devnull, "w")
        return 1
    except OSError as e:
        print(f"ERROR: cannot write '{out_path}': {e.strerror or e}",
              file=sys.stderr)
    return 1


def _convert_file(args, path, out_path, data):
    if args.info:
        _a = analyze_blend(data, filename=path)
        _pv = _a.pop("scene_preview") or {}
        _a["preview"] = {"objects": len(_pv.get("items") or ()),
                         "faces": _pv.get("faces", 0),
                         "animated": bool(_pv.get("anim")),
                         "notes": _pv.get("notes") or []}
        _txt = json.dumps(_a, indent=2, ensure_ascii=False, default=str)
        if out_path:
            with open(out_path, "w", encoding="utf-8") as _fh:
                _fh.write(_txt + "\n")
            print(f"wrote analysis to {out_path}")
        else:
            print(_txt)
        return 0
    opts = {"max_verts": 6000, "kompakt": True} if args.compact else {}
    opts.update(rekonstruktiv=args.reconstruct, include_uvs=not args.no_uvs,
                embed_images=not args.no_images,
                comments=not args.no_comments,
                auto_reduce=not args.no_auto_reduce,
                save_blend=args.save_blend, target_verts=args.target_verts,
                weld=args.weld, max_output_mb=args.max_output_mb)
    if args.jobs is not None:
        opts["jobs"] = args.jobs or "off"
    code, st = export_blend_to_code(data, filename=os.path.basename(path),
                                    options=opts)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as _fh:
            _fh.write(code)
        print(f"Code written to {out_path} "
              f"({st['code_chars']} chars, {st['objects']} objects)",
              file=sys.stderr)
    else:
        sys.stdout.write(code)
    for w in st.get("warnings", []):
        print(f"# Warning: {w}", file=sys.stderr)
    return 0





# ======================================================================

# Embedded web interface (index.html)

# ======================================================================

INDEX_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Blend → Code — convert .blend to bpy code</title>
<style>
  * { box-sizing: border-box; }
  html { color-scheme: dark; }
  body { margin:0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         background: radial-gradient(1100px 480px at 50% -8%, #201409 0%, #0b0b0d 55%) fixed, #0b0b0d;
         color:#ececf1; }
  .wrap { max-width: 980px; margin: 0 auto; padding: 34px 20px 70px; }
  h1 { font-size: 26px; font-weight: 700; letter-spacing: -0.02em; margin: 0 0 6px; }
  h1 .accent { color:#f5792a; }
  .sub { color:#9c9ca6; font-size: 14.5px; line-height: 1.5; margin: 0 0 22px; max-width: 660px; }
  .sub b { color:#d8d8de; }
  #drop { border: 1.5px dashed #3d3d47; border-radius: 16px;
          background: linear-gradient(180deg,#141417,#101012);
          padding: 34px 20px; text-align:center; cursor:pointer;
          transition: border-color .15s, background .15s, box-shadow .15s; }
  #drop:hover, #drop.over, #drop:focus-visible { border-color:#f5792a;
          background: linear-gradient(180deg,#1a1512,#121012);
          box-shadow: 0 0 0 4px rgba(245,121,42,.12); outline:none; }
  #drop .big { font-size: 17px; font-weight: 600; }
  #drop .small { color:#8b8b96; font-size: 13px; margin-top: 5px; }
  #fname { margin-top: 10px; font-weight: 600; color:#f5792a; word-break: break-all; min-height: 18px; }
  .row { display:flex; flex-wrap:wrap; gap: 10px 18px; align-items:center; margin: 16px 0 0;
         background:#131316; border:1px solid #26262c; border-radius: 14px; padding: 13px 18px; }
  .row label { font-size: 14px; display:flex; gap:7px; align-items:center; cursor:pointer; color:#cfcfd6; }
  .card { background:#141419; border:1px solid #26262c; border-radius:16px; padding:14px 18px; margin-bottom:14px; }
  .card-title { font-size:13px; font-weight:700; letter-spacing:.06em; text-transform:uppercase; color:#f5792a; margin-bottom:10px; }
  .card .row { margin-top:0; }
  .analysis { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:14px; }
  .achip { background:#1c1c21; border:1px solid #2c2c34; border-radius:999px; padding:5px 12px; font-size:13px; color:#cfd3da; }
  .achip b { color:#ffffff; }
  .achip.warn { border-color:#6b5312; color:#ffd97a; }
  .achip.ok { border-color:#1f4d2e; color:#9fe8b4; }
  label.disabled-opt { opacity:.45; }
  #convertBtn { font-size:15px; padding:12px 24px; }
  #convertBtn:disabled { opacity:.45; cursor:not-allowed; filter:none; }
  input[type=checkbox] { accent-color:#f5792a; width:16px; height:16px; cursor:pointer; }
  select { font: inherit; font-size: 14px; padding: 7px 10px; border-radius: 9px; border:1px solid #34343e;
           background:#1b1b1f; color:#ececf1; cursor:pointer; }
  select:focus { outline:none; border-color:#f5792a; box-shadow: 0 0 0 3px rgba(245,121,42,.18); }
  button { font: inherit; font-size: 14px; font-weight:600; padding: 8px 16px; border-radius: 10px;
           border:1px solid transparent; background: linear-gradient(180deg,#ff8a3d,#ee6a12);
           color:#fff; cursor:pointer; box-shadow: 0 2px 10px rgba(238,106,18,.35);
           transition: filter .12s, transform .05s; }
  button:hover { filter: brightness(1.08); }
  button:active { transform: translateY(1px); }
  button:focus-visible, #previewCanvas:focus-visible, input:focus-visible { outline:2px solid #f5792a; outline-offset:2px; }
  button.secondary { background:#1c1c21; color:#ececf1; border-color:#34343e; box-shadow:none; }
  button.secondary:hover { border-color:#f5792a; color:#ffb27a; filter:none; }
  #status { margin: 14px 2px 0; font-size: 14px; color:#9c9ca6; min-height: 20px; }
  #err { display:none; margin-top:12px; background:#2a1215; border:1px solid #6e2430; color:#ff9aa5;
         border-radius: 12px; padding: 12px 14px; font-size: 14px; }
  #warn { display:none; margin-top:12px; background:#241c08; border:1px solid #6b5312; color:#ffd97a;
          border-radius: 12px; padding: 12px 14px; font-size: 13.5px; white-space: pre-wrap; }
  #result { display:none; margin-top: 18px; }
  .bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom: 10px; }
  #stats { font-size: 13.5px; color:#9c9ca6; margin-right:auto; }
  pre { background:#0e0e11; color:#dbe4ef; border:1px solid #23232a; border-radius: 14px;
        padding: 16px 18px; overflow:auto; max-height: 62vh; font-size: 12.5px;
        line-height: 1.5; margin:0; }
  pre::-webkit-scrollbar { width:10px; height:10px; }
  pre::-webkit-scrollbar-thumb { background:#2c2c34; border-radius:6px; }
  pre::-webkit-scrollbar-track { background:transparent; }
  code { font-family: ui-monospace, "Cascadia Code", Consolas, monospace; }
  .preview-card { background: radial-gradient(700px 320px at 50% 0%, #17171c 0%, #101013 70%);
        border:1px solid #26262c; border-radius:16px; padding:16px 16px 10px; margin-bottom:14px; }
  #previewCanvas { display:block; width:100%; touch-action:none; cursor:grab; border-radius:8px; background:linear-gradient(#454e5e, #15181e); user-select:none; -webkit-user-select:none; }
  #previewCanvas:active { cursor:grabbing; }
  .preview-card .cap { font-size:12.5px; color:#8b8b96; margin-top:8px; text-align:center; }
  .preview-card .cap b { color:#f0f0f4; }
  .preview-tools { display:flex; gap:8px; align-items:center; margin-bottom:10px;
                   font-size:13px; color:#9c9ca6; flex-wrap:wrap; }
  #err { white-space: pre-wrap; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Blend <span class="accent">→</span> Code</h1>
  <p class="sub">A <b>.blend</b> file becomes executable <b>bpy</b> Python code — to copy into an AI chat or run directly in Blender. The file stays on this machine. Zstd-compressed files (modern Blender) are read automatically — no extra installation needed.</p>

  <div class="card">
    <div class="card-title">1 · Choose file</div>
    <div id="drop" tabindex="0">
      <div class="big">.blend file(s): drag &amp; drop here or click</div>
      <div class="small">Multiple selection possible · zstd-compressed files are supported automatically</div>
      <div id="fname"></div>
    </div>
    <input type="file" id="file" accept=".blend" hidden multiple>
  </div>

  <div class="card" id="step2" style="display:none">
    <div class="card-title">2 · Detection &amp; options</div>
    <div id="analysis" class="analysis"></div>
    <div class="row">
      <label>Scope
        <select id="mode">
          <option value="alles">Everything (max. detail)</option>
          <option value="mittel">Chat-friendly (~25k vertices)</option>
          <option value="kompakt">Compact (smallest .py, compressed data, ~6k vertices)</option>
          <option value="rekonstruktiv">Reconstructive (detect primitives – shortest code)</option>
        </select>
      </label>
      <label><input type="checkbox" id="optGeometry" checked> Geometry</label>
      <label><input type="checkbox" id="optReduce" checked> Auto-reduce (smart)</label>
      <label><input type="checkbox" id="optSaveBlend"> Also save .blend when running</label>
      <label>Target vertices <input type="number" id="optTarget" min="1000" step="1000" placeholder="auto" style="width:92px"></label>
      <label><input type="checkbox" id="optWeld"> Weld duplicate vertices</label>
      <label><input type="checkbox" id="optAnimation" checked> Animation &amp; drivers</label>
      <label><input type="checkbox" id="optNodes" checked> Material nodes</label>
      <label><input type="checkbox" id="optTexts" checked> Script texts</label>
      <label><input type="checkbox" id="optUVs" checked> UV data</label>
      <label><input type="checkbox" id="optImages" checked> Embed images</label>
      <label><input type="checkbox" id="optComments"> Comments</label>
      <label><input type="checkbox" id="optMaxOut" checked> Limit output to 25 MB (auto-reduce)</label>
      <label>Preset
        <select id="preset">
          <option value="">Default</option>
          <option value="geo">Geometry only</option>
          <option value="mini">Minimal (short)</option>
        </select>
      </label>
    </div>
    <div class="small" id="optHint" style="margin-top:8px"></div>
  </div>

  <div class="card">
    <div class="card-title">3 · Convert</div>
    <button id="convertBtn" type="button" disabled>Convert now</button>
    <span class="small" id="convertHint"> First choose a file (step 1) – it will be analyzed automatically.</span>
    <div id="convProgressWrap" style="display:none; margin-top:14px">
      <div style="display:flex; justify-content:space-between; font-size:13px; color:#9c9ca6">
        <span id="convStage">Working…</span><span id="convPct">0%</span>
      </div>
      <div role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" aria-label="Conversion progress" style="height:10px; background:#1c1c21; border:1px solid #34343e; border-radius:999px; overflow:hidden; margin-top:6px">
        <div id="convBar" style="height:100%; width:0%; background:linear-gradient(90deg,#ff8a3d,#ee6a12); transition:width .25s"></div>
      </div>
    </div>
  </div>

    <div class="preview-card" id="previewCard" style="display:none">
      <div class="preview-tools">
        <label>Preview: <select id="previewSel"></select></label>
        <button id="wireBtn" class="secondary" type="button">Wireframe</button>
        <button id="resetViewBtn" class="secondary" type="button">Reset view</button>
        <button id="cameraBtn" class="secondary" type="button">Camera view</button>
      </div>
      <div id="previewBox"></div>
      <div id="animControls" style="display:none;align-items:center;gap:8px;margin-top:6px">
        <button id="animPlayBtn" type="button" style="flex:0 0 auto">▶ Play</button>
        <input id="animSlider" type="range" min="0" max="0" value="0" step="1" style="flex:1 1 auto" aria-label="Animation frame">
        <span id="animLabel" class="small" style="flex:0 0 auto"></span>
      </div>
      <div class="cap"><b id="previewInfo"></b> · Drag = orbit · Wheel = zoom · Shift+drag = pan · Double-click = reset</div>
      <div class="cap" id="previewNotes"></div>
    </div>
  <div id="status"></div>
  <div id="err"></div>
  <div id="warn"></div>

  <div id="result">
    <div class="bar">
      <span id="stats"></span>
      <button id="copyBtn" type="button">Copy code</button>
      <button id="dlBtn" class="secondary" type="button">.py save</button>
      <button id="checkBtn" class="secondary" type="button">Check code</button>
    </div>
    <pre><code id="code"></code></pre>
  </div>
</div>
<script>
(function(){
  var drop = document.getElementById('drop'), fileInp = document.getElementById('file');
  var fnameEl = document.getElementById('fname'), statusEl = document.getElementById('status');
  var errEl = document.getElementById('err'), warnEl = document.getElementById('warn');
  var resultEl = document.getElementById('result'), codeEl = document.getElementById('code');
  var statsEl = document.getElementById('stats');
  var currentFile = null, currentCode = '', running = false;
  var pendingFiles = [];
  var convertBtn = document.getElementById('convertBtn');

  function params(){
    var p = new URLSearchParams();
    p.set('mode', document.getElementById('mode').value);
    p.set('geometry', document.getElementById('optGeometry').checked ? '1' : '0');
    p.set('animation', document.getElementById('optAnimation').checked ? '1' : '0');
    p.set('nodes', document.getElementById('optNodes').checked ? '1' : '0');
    p.set('texts', document.getElementById('optTexts').checked ? '1' : '0');
    p.set('uvs', document.getElementById('optUVs').checked ? '1' : '0');
    p.set('images', document.getElementById('optImages').checked ? '1' : '0');
    p.set('comments', document.getElementById('optComments').checked ? '1' : '0');
    p.set('maxoutputmb', document.getElementById('optMaxOut').checked ? '25' : '0');
    p.set('reduce', document.getElementById('optReduce').checked ? '1' : '0');
    p.set('saveblend', document.getElementById('optSaveBlend').checked ? '1' : '0');
    var _tvEl = document.getElementById('optTarget');
    p.set('targetverts', (_tvEl && parseInt(_tvEl.value, 10) >= 1000) ? String(parseInt(_tvEl.value, 10)) : '0');
    p.set('weld', document.getElementById('optWeld').checked ? '1' : '0');
    return p.toString();
  }
  function setError(msg){
    if (msg){ errEl.textContent = msg; errEl.style.display = 'block'; }
    else { errEl.style.display = 'none'; }
  }
  function setWarnings(list){
    warnEl.textContent = 'Notes:\n' + (list || []).join('\n');
    warnEl.style.display = list && list.length ? 'block' : 'none';
  }
  function fmt(n){ return n.toLocaleString('en-US'); }

  var currentFiles = [], batchCodes = {}, parseErrors = [];

  function fmtSize(n){
    n = n || 0;
    if (n >= 1048576) return (n/1048576).toFixed(1) + ' MB';
    if (n >= 1024) return Math.round(n/1024) + ' KB';
    return n + ' B';
  }
  function chip(txt, cls){
    return '<span class="achip' + (cls ? ' ' + cls : '') + '">' + txt + '</span>';
  }
  function setOpt(id, enabled, check){
    var el = document.getElementById(id);
    if (!el) return;
    el.disabled = !enabled;
    if (check != null) el.checked = check;
    var lab = el.closest ? el.closest('label') : null;
    if (lab) lab.classList.toggle('disabled-opt', !enabled);
  }
  function renderAnalysis(a){
    var chips = [];
    if (a.version) chips.push(chip('Blender <b>' + a.version + '</b>'));
    chips.push(chip('<b>' + fmt(a.objects || 0) + '</b> objects'));
    if ((a.vertices || 0) > 100000) chips.push(chip('<b>' + fmt(a.vertices) + '</b> vertices – smart auto-reduce applies', 'warn'));
    chips.push(chip('<b>' + fmt(a.meshes || 0) + '</b> Meshes'));
    if (a.materials) chips.push(chip('<b>' + fmt(a.materials) + '</b> materials'));
    chips.push(chip('<b>' + fmt(a.vertices || 0) + '</b> Vertices'));
    chips.push(chip('<b>' + fmt(a.polygons || 0) + '</b> polygons'));
    if (a.images_count){
      var it = '<b>' + a.images_count + '</b> images';
      if (a.images_packed) it += ' · ' + a.images_packed + ' embedded (' + fmtSize(a.images_packed_size) + ')';
      chips.push(chip(it, a.images_packed ? 'ok' : 'warn'));
    } else {
      chips.push(chip('No images', 'warn'));
    }
    chips.push(a.has_animation ? chip('Animation/drivers: <b>yes</b>', 'ok') : chip('No animation', 'warn'));
    if (a.curves) chips.push(chip('<b>' + fmt(a.curves) + '</b> curves'));
    if (a.texts) chips.push(chip('<b>' + fmt(a.texts) + '</b> text blocks'));
    chips.push(chip(fmtSize(a.file_size || 0)));
    document.getElementById('analysis').innerHTML = chips.join('');
    var notes = [];
    if (a.unreadable) notes.push(a.unreadable + ' parts of the file could not be read and are missing in the preview.');
    if (!a.images_count){
      setOpt('optImages', false, false);
      notes.push('“Embed images” is disabled because the file contains no images (that would not lengthen the .py anyway).');
    } else {
      setOpt('optImages', true, null);
      if (!a.images_packed) notes.push('Images exist but are not packed into the .blend – embedding is not possible then (only name/path is referenced).');
    }
    if (!a.has_animation){
      setOpt('optAnimation', false, false);
      notes.push('No animation/drivers in the file – option disabled.');
    } else setOpt('optAnimation', true, null);
    if (!a.texts) setOpt('optTexts', false, false); else setOpt('optTexts', true, null);
    if (a.vertices > 25000){
      notes.push('Note: this file has over 25,000 vertices – mode “Chat-friendly” or “Compact” produces a much smaller .py. With Auto-reduce on, oversized meshes are smart-reduced (same look, fewer faces) instead of being cut off.');
    }
    document.getElementById('optHint').textContent = notes.join(' ');
  }
  function selectFiles(files){
    if (!files || !files.length || running) return;
    pendingFiles = files.slice();
    fnameEl.textContent = files.map(function(f){ return f.name + ' (' + fmtSize(f.size) + ')'; }).join(', ');
    document.getElementById('step2').style.display = 'block';
    document.getElementById('analysis').innerHTML = chip('Analyzing file …');
    document.getElementById('optHint').textContent = '';
    convertBtn.disabled = true;
    document.getElementById('convertHint').textContent = ' Analysis running …';
    setError(null); warnEl.style.display = 'none'; resultEl.style.display = 'none';
    document.getElementById('previewCard').style.display = 'none';
    var file = files[0];
    fetch('/api/analyze', {
      method: 'POST',
      headers: { 'X-Filename': encodeURIComponent(file.name) },
      body: file
    }).then(function(r){ return r.json().then(function(j){ return {ok: r.ok, j: j}; }); })
      .then(function(res){
        if (!res.ok || res.j.error){
          document.getElementById('analysis').innerHTML = '';
          setError('Analysis: ' + (res.j.error || 'Unknown error.'));
          document.getElementById('convertHint').textContent = ' Could not read the file – please choose another .blend file.';
          return;
        }
        renderAnalysis(res.j);
        setupPreview(res.j.scene_preview);
        if (!res.j.scene_preview) setWarnings(res.j.warnings);
        convertBtn.disabled = false;
        document.getElementById('convertHint').textContent = files.length > 1
          ? ' ' + files.length + ' files ready – converting creates one .py per file (ZIP download).'
          : ' Ready – adjust the options above if needed, then convert.';
      })
      .catch(function(e){
        document.getElementById('analysis').innerHTML = '';
        setError('Analysis failed: ' + e.message);
        document.getElementById('convertHint').textContent = ' Please try again or choose another file.';
      });
  }
  function run(file){ return runBatch([file]); }
  function runBatch(files){
    if (!files || !files.length || running) return Promise.resolve();
    running = true;
    currentFiles = files.slice();
    currentFile = files[0];
    currentCode = '';
    batchCodes = {};
    parseErrors = [];
    fnameEl.textContent = files.map(function(f){ return f.name; }).join(', ');
    setError(null); warnEl.style.display = 'none'; resultEl.style.display = 'none';
    convertBtn.disabled = true;
    convertBtn.textContent = 'Converting…';
    setConvProgress(0, 'Starting…');
    statusEl.textContent = 'Reading and converting …';
    var chain = Promise.resolve();
    files.forEach(function(file){
      chain = chain.then(function(){
        return parseOne(file).then(function(res){
          if (!res) return;
          // after a reduction of the meshes: show what is left
          if (file === files[0] && res.j.stats && res.j.stats.scene_preview) setupPreview(res.j.stats.scene_preview);
        });
      });
    });
    return chain.then(function(){
      running = false;
      if (parseErrors.length) setError(parseErrors.join('\n'));
      if (currentCode){
        codeEl.textContent = currentCode;
        resultEl.style.display = 'block';
        document.getElementById('dlBtn').textContent =
          Object.keys(batchCodes).length > 1 ? 'Save .zip (all)' : 'Save .py';
      }
      statusEl.textContent = '';
      hideConvProgress();
      convertBtn.textContent = 'Convert now';
      convertBtn.disabled = !pendingFiles.length;
      document.getElementById('convertHint').textContent = currentCode
        ? ' Done – download or copy the code below.'
        : ' Finished with errors – see the message above.';
    });
  }
  function setConvProgress(pct, label){
    var wrap = document.getElementById('convProgressWrap');
    if (!wrap) return;
    wrap.style.display = 'block';
    var p = Math.max(0, Math.min(100, Math.round(pct || 0)));
    document.getElementById('convBar').style.width = p + '%';
    document.getElementById('convBar').parentNode.setAttribute('aria-valuenow', p);
    document.getElementById('convPct').textContent = p + '%';
    if (label) document.getElementById('convStage').textContent = label;
  }
  function hideConvProgress(){
    var wrap = document.getElementById('convProgressWrap');
    if (wrap) wrap.style.display = 'none';
  }
  function handleParseResult(res, file){
    if (!res.ok || res.j.error){
      parseErrors.push(file.name + ': ' + (res.j.error || 'Unknown error.'));
      return null;
    }
    batchCodes[file.name] = res.j.code;
    if (!currentCode) currentCode = res.j.code;
    var s = res.j.stats || {};
    if (file === currentFiles[0]){
      var parts = [];
      if (s.objects != null) parts.push(fmt(s.objects) + ' objects');
      if (s.meshes != null) parts.push(fmt(s.meshes) + ' meshes');
      if (s.materials != null) parts.push(fmt(s.materials) + ' materials');
      if (s.vertices != null) parts.push(fmt(s.vertices) + ' vertices');
      if (s.declared_vertices != null && s.vertices != null && s.declared_vertices !== s.vertices) parts.push(fmt(s.declared_vertices) + ' → ' + fmt(s.vertices) + ' after reduction');
      if (s.reduced) parts.push('(geometry smart-reduced)');
      parts.push(fmt(res.j.code.length) + ' chars of code');
      if (s.truncated && !s.reduced) parts.push('(geometry truncated)');
      statsEl.textContent = parts.join(' · ');
      var w = res.j.warnings || [];
      setWarnings(w);
    }
    return res;
  }
  function pollJob(jobId, file){
    return new Promise(function(resolve){
      function tick(){
        fetch('/api/convert/status?id=' + encodeURIComponent(jobId))
          .then(function(r){ return r.json(); })
          .then(function(j){
            if (typeof j.progress === 'number') setConvProgress(j.progress, j.stage || 'Working…');
            if (j.state === 'done'){
              setConvProgress(100, 'Done');
              resolve(handleParseResult({ok: true, j: {code: j.code, stats: j.stats, warnings: j.warnings}}, file));
            } else if (j.state === 'error' || j.error){
              parseErrors.push(file.name + ': ' + (j.error || 'Unknown error.'));
              resolve(null);
            } else {
              setTimeout(tick, 200);
            }
          })
          .catch(function(e){
            parseErrors.push(file.name + ': Request failed: ' + e.message);
            resolve(null);
          });
      }
      tick();
    });
  }
  function parseOne(file){
    setConvProgress(1, 'Uploading ' + file.name + ' …');
    return fetch('/api/convert?' + params(), {
      method: 'POST',
      headers: { 'X-Filename': encodeURIComponent(file.name) },
      body: file
    }).then(function(r){ return r.json().then(function(j){ return {ok: r.ok, j: j}; }); })
      .then(function(res){
        if (!res.ok || res.j.error){
          parseErrors.push(file.name + ': ' + (res.j.error || 'Unknown error.'));
          return null;
        }
        return pollJob(res.j.job, file);
      })
      .catch(function(e){
        parseErrors.push(file.name + ': Request failed: ' + e.message);
        return null;
      });
  }
  // ---- 3D viewer ----
  // Draws with WebGL 2; without it a slower renderer in plain JavaScript
  // makes the same picture on a 2D canvas (also with "?software" in the URL).
  var viewer = (function(){
    var box = document.getElementById('previewBox');
    var canvas = null, gl = null, prog = null, uni = {}, trash = [];
    var data = null, geoms = [], images = [], batches = [], grid = null;
    var origin = [0, 0, 0], bounds = [], focus = null, reach = 1;
    var view = null, mode = 0, only = '', frame = -1, queued = false;
    var WIRE = [0.96, 0.27, 0.03];

    function decode(text, Type){
      var raw = atob(text || ''), n = raw.length, bytes = new Uint8Array(n);
      for (var i = 0; i < n; i++) bytes[i] = raw.charCodeAt(i);
      return new Type(bytes.buffer);
    }

    // -- Geometry --
    function earClip(co, loops, start, n, out){
      // triangles of a polygon with more than four corners, as local numbers
      var i, a, b, nx = 0, ny = 0, nz = 0;
      for (i = 0; i < n; i++){
        a = 3 * loops[start + i]; b = 3 * loops[start + (i + 1) % n];
        nx += (co[a+1] - co[b+1]) * (co[a+2] + co[b+2]);
        ny += (co[a+2] - co[b+2]) * (co[a] + co[b]);
        nz += (co[a] - co[b]) * (co[a+1] + co[b+1]);
      }
      var ax = Math.abs(nx), ay = Math.abs(ny), az = Math.abs(nz), u, v, s;
      if (ax >= ay && ax >= az){ u = 1; v = 2; s = nx; }
      else if (ay >= az){ u = 2; v = 0; s = ny; }
      else { u = 0; v = 1; s = nz; }
      var x = new Float64Array(n), y = new Float64Array(n), next = [], prev = [];
      for (i = 0; i < n; i++){
        a = 3 * loops[start + i];
        x[i] = co[a + u] * (s < 0 ? -1 : 1); y[i] = co[a + v];
        next.push((i + 1) % n); prev.push((i + n - 1) % n);
      }
      function area(p, q, r){
        return (x[q] - x[p]) * (y[r] - y[p]) - (y[q] - y[p]) * (x[r] - x[p]);
      }
      function same(p, q){ return x[p] === x[q] && y[p] === y[q]; }
      function isEar(p, q, r){
        if (area(p, q, r) <= 0) return false;
        for (var k = next[r]; k !== p; k = next[k]){
          if (area(prev[k], k, next[k]) > 0 || same(k, p) || same(k, q) || same(k, r)) continue;
          if (area(p, q, k) >= 0 && area(q, r, k) >= 0 && area(r, p, k) >= 0) return false;
        }
        return true;
      }
      var left = n, at = 0, tries = 0;
      while (left > 3){
        // without an ear (crossing outline) cut any corner
        if (isEar(prev[at], at, next[at]) || tries > left){
          out.push(prev[at], at, next[at]);
          next[prev[at]] = next[at]; prev[next[at]] = prev[at];
          left--; tries = 0; at = next[next[at]];
        } else { at = next[at]; tries++; }
      }
      out.push(prev[at], at, next[at]);
    }
    function normals(g){
      // area-weighted mean of the faces at every vertex
      var co = g.co, loops = g.loops, sum = new Float32Array(co.length), s = 0;
      for (var f = 0; f < g.count; f++){
        var n = g.sizes ? g.sizes[f] : g.size, x = 0, y = 0, z = 0, k, a, b;
        a = 3 * loops[s + n - 1];
        for (k = 0; k < n; k++){
          b = 3 * loops[s + k];
          x += (co[a+1] - co[b+1]) * (co[a+2] + co[b+2]);
          y += (co[a+2] - co[b+2]) * (co[a] + co[b]);
          z += (co[a] - co[b]) * (co[a+1] + co[b+1]);
          a = b;
        }
        for (k = 0; k < n; k++){
          b = 3 * loops[s + k]; sum[b] += x; sum[b+1] += y; sum[b+2] += z;
        }
        s += n;
      }
      for (k = 0; k < sum.length; k += 3){
        var len = Math.sqrt(sum[k]*sum[k] + sum[k+1]*sum[k+1] + sum[k+2]*sum[k+2]) || 1;
        sum[k] /= len; sum[k+1] /= len; sum[k+2] /= len;
      }
      return sum;
    }
    function perCorner(g, values){
      if (!g.uv) return values;
      var out = new Float32Array(g.loops.length * 3);
      for (var i = 0; i < g.loops.length; i++)
        for (var a = 0; a < 3; a++) out[3*i + a] = values[3*g.loops[i] + a];
      return out;
    }
    function makeGeom(d){
      if (d.text) return textGeom(d.text);
      var g = { co: decode(d.co, Float32Array), loops: decode(d.loops, Uint32Array),
                count: d.count || 0, size: d.size, groups: [], lines: null,
                sizes: d.sizes ? decode(d.sizes, Uint32Array) : null,
                loose: d.lines ? decode(d.lines, Uint32Array) : null,
                uv: d.uv ? decode(d.uv, Float32Array) : null };
      var tags = d.tags ? decode(d.tags, Uint16Array) : null, f, n, s, t;
      var room = {}, order = [];
      for (f = 0; f < g.count; f++){
        t = tags ? tags[f] : d.tag;
        if (room[t] === undefined){ room[t] = 0; order.push(t); }
        room[t] += 3 * ((g.sizes ? g.sizes[f] : g.size) - 2);
      }
      var total = 0;
      order.sort(function(a, b){ return a - b; }).forEach(function(t){
        g.groups.push({ tag: t, start: total, count: room[t] });
        var n = room[t]; room[t] = total; total += n;
      });
      var index = g.index = new Uint32Array(total), loops = g.loops, co = g.co;
      function crossing(a, b, c, e){
        // whether the triangles a-b-c and a-c-e of a quad face the same side
        a = 3*loops[a]; b = 3*loops[b]; c = 3*loops[c]; e = 3*loops[e];
        var ux = co[c]-co[a], uy = co[c+1]-co[a+1], uz = co[c+2]-co[a+2];
        var vx = co[b]-co[a], vy = co[b+1]-co[a+1], vz = co[b+2]-co[a+2];
        var wx = co[e]-co[a], wy = co[e+1]-co[a+1], wz = co[e+2]-co[a+2];
        return (vy*uz - vz*uy)*(uy*wz - uz*wy) + (vz*ux - vx*uz)*(uz*wx - ux*wz)
          + (vx*uy - vy*ux)*(ux*wy - uy*wx) >= 0;
      }
      for (f = 0, s = 0; f < g.count; f++, s += n){
        n = g.sizes ? g.sizes[f] : g.size; t = tags ? tags[f] : d.tag;
        var tri = n === 3 ? [0, 1, 2] : [];
        if (n === 4) tri = crossing(s, s+1, s+2, s+3) ? [0, 1, 2, 0, 2, 3] : [1, 2, 3, 1, 3, 0];
        else if (n > 4) earClip(co, loops, s, n, tri);
        for (var k = 0; k < tri.length; k++)
          index[room[t]++] = g.uv ? s + tri[k] : loops[s + tri[k]];
      }
      if (d.bones) g.skin = { bones: d.bones, rest: g.co.slice(), index: decode(d.bi, Uint16Array),
                              weight: decode(d.bw, Float32Array), mats: decode(d.bm, Float32Array) };
      finish(g);
      return g;
    }
    function finish(g){
      // everything that follows from the positions of the vertices
      g.pos = perCorner(g, g.co);
      g.nor = perCorner(g, normals(g));
      var lo = [1e30, 1e30, 1e30], hi = [-1e30, -1e30, -1e30];
      for (var i = 0; i < g.co.length; i++){
        var a = i % 3, v = g.co[i];
        if (v < lo[a]) lo[a] = v;
        if (v > hi[a]) hi[a] = v;
      }
      g.lo = lo; g.hi = hi;
    }
    function bend(g, i){
      // move the vertices with the bones at a frame of the animation
      var k = g.skin, co = g.co, m = k.mats, first = i * k.bones * 12;
      for (var v = 0; v < co.length / 3; v++){
        var x = k.rest[3*v], y = k.rest[3*v+1], z = k.rest[3*v+2], X = 0, Y = 0, Z = 0, sum = 0;
        for (var j = 4*v; j < 4*v + 4; j++){
          var w = k.weight[j], b = first + 12 * k.index[j];
          if (!w) continue;
          sum += w;
          X += w * (m[b]*x + m[b+1]*y + m[b+2]*z + m[b+3]);
          Y += w * (m[b+4]*x + m[b+5]*y + m[b+6]*z + m[b+7]);
          Z += w * (m[b+8]*x + m[b+9]*y + m[b+10]*z + m[b+11]);
        }
        if (sum){ co[3*v] = X; co[3*v+1] = Y; co[3*v+2] = Z; }
      }
      finish(g);
      if (gl && g.vao){ upload(g.bufs.pos, g.pos); upload(g.bufs.nor, g.nor); }
    }
    function textGeom(t){
      // a text in the font of the browser, drawn on a rectangle
      var c = document.createElement('canvas'), x = c.getContext('2d'), px = 64, fit = 1;
      function font(){
        x.font = px * fit + 'px Arial, "Liberation Sans", Helvetica, sans-serif';
        if ('letterSpacing' in x) x.letterSpacing = ((t.gap - 1) * 0.3 * px) + 'px';
      }
      x.font = px + 'px Arial, "Liberation Sans", Helvetica, sans-serif';
      // as wide as in the font of Blender, whatever font the browser has
      fit = 5.5 * px / (x.measureText('Hallo Blender').width || 6 * px);
      font();
      var limit = t.box[2] / t.size * px, rows = [];
      t.s.split('\n').forEach(function(row){
        if (!limit){ rows.push(row); return; }
        var line = '';
        row.split(' ').forEach(function(word){
          var longer = line ? line + ' ' + word : word;
          if (line && x.measureText(longer).width > limit){ rows.push(line); line = word; }
          else line = longer;
        });
        rows.push(line);
      });
      var wide = 1;
      rows.forEach(function(r){ wide = Math.max(wide, x.measureText(r).width); });
      var high = (rows.length - 1) * t.line * px + 1.3 * px;
      var k = Math.min(1, 2048 / wide, 2048 / high), unit = t.size / px;
      c.width = Math.ceil(wide * k) + 2; c.height = Math.ceil(high * k) + 2;
      x.scale(k, k); font(); x.fillStyle = '#fff';
      var right = t.ax === 'RIGHT' ? 1 : (t.ax === 'CENTER' ? 0.5 : 0);
      rows.forEach(function(r, i){
        x.fillText(r, (wide - x.measureText(r).width) * right, px + i * t.line * px);
      });
      var width = t.box[2] || 0, base = 1.0 * t.size, rest = high * unit - base;
      var x0 = t.x + t.box[0] + (width - wide * unit) * right;
      var top = { TOP: 0, CENTER: high * unit / 2, BOTTOM: high * unit,
                  BOTTOM_BASELINE: high * unit - rest + (rows.length - 1) * t.line * t.size
                }[t.ay];
      top = t.y + t.box[1] + (top === undefined ? base : top);
      var x1 = x0 + c.width / k * unit, y1 = top - c.height / k * unit;
      var g = { co: new Float32Array([x0, y1, 0, x1, y1, 0, x1, top, 0, x0, top, 0]),
                loops: new Uint32Array([0, 1, 2, 3]), count: 1, size: 4, sizes: null,
                uv: new Float32Array([0, 0, 1, 0, 1, 1, 0, 1]), loose: null, lines: null,
                index: new Uint32Array([0, 1, 2, 0, 2, 3]),
                groups: [{ tag: 1, start: 0, count: 6 }], mask: { source: c } };
      finish(g);
      return g;
    }
    function edgesOf(g){
      if (g.lines) return g.lines;
      var out = [], s = 0, i;
      for (var f = 0; f < g.count; f++){
        var n = g.sizes ? g.sizes[f] : g.size;
        for (var k = 0; k < n; k++)
          out.push(g.uv ? s + k : g.loops[s + k], g.uv ? s + (k+1)%n : g.loops[s + (k+1)%n]);
        s += n;
      }
      if (g.loose && !g.uv) for (i = 0; i < g.loose.length; i++) out.push(g.loose[i]);
      g.lines = new Uint32Array(out);
      return g.lines;
    }

    // -- Scene --
    function matrixAt(item, i){
      var m = item.m;
      if (i >= 0 && item.a !== undefined){
        var o = (item.a * data.anim.count + i) * 12;
        m = data.moved.subarray(o, o + 12);
      }
      return m;
    }
    function place(b){
      // matrices of the copies of a batch, relative to the origin
      b.items.forEach(function(item, k){
        var m = matrixAt(item, frame);
        for (var a = 0; a < 12; a++) b.mats[12*k + a] = m[a];
        for (a = 0; a < 3; a++) b.mats[12*k + 4*a + 3] = m[4*a + 3] - origin[a];
      });
      if (gl) upload(b.buf, b.mats);
    }
    function measure(){
      // box around every object
      bounds = [];
      data.items.forEach(function(item){
        if (only && item.n !== only) return;
        var g = geoms[item.g], m = matrixAt(item, frame), lo = [0,0,0], hi = [0,0,0];
        if (!g || g.lo[0] > g.hi[0]) return;
        for (var a = 0; a < 3; a++){
          lo[a] = hi[a] = m[4*a + 3];
          for (var b = 0; b < 3; b++){
            var p = m[4*a + b] * g.lo[b], q = m[4*a + b] * g.hi[b];
            lo[a] += Math.min(p, q); hi[a] += Math.max(p, q);
          }
        }
        if (isFinite(lo[0] + lo[1] + lo[2] + hi[0] + hi[1] + hi[2])) bounds.push({ lo: lo, hi: hi, faces: g.count });
      });
    }
    function around(list){
      var lo = [1e30, 1e30, 1e30], hi = [-1e30, -1e30, -1e30];
      list.forEach(function(b){
        for (var a = 0; a < 3; a++){ lo[a] = Math.min(lo[a], b.lo[a]); hi[a] = Math.max(hi[a], b.hi[a]); }
      });
      return { lo: lo, hi: hi, size: Math.hypot(hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2]) };
    }
    function findFocus(){
      // The part of the scene to look at: single huge floors, skies or far
      // away objects would make everything else as small as a dot.
      var rest = bounds.slice(), whole = around(rest), best = whole, removed = 0;
      var most = Math.max(2, Math.floor(rest.length / 4)), faces = 0, size = whole.size;
      rest.forEach(function(b){ faces += b.faces; });
      while (rest.length > 1 && removed < most){
        var ends = {}, smallest = null, which = -1;
        for (var a = 0; a < 3; a++){
          var l = 0, h = 0;
          for (var i = 1; i < rest.length; i++){
            if (rest[i].lo[a] < rest[l].lo[a]) l = i;
            if (rest[i].hi[a] > rest[h].hi[a]) h = i;
          }
          ends[l] = ends[h] = 1;
        }
        Object.keys(ends).forEach(function(k){
          if (rest[k].faces * 2 > faces) return;
          var b = around(rest.filter(function(_, i){ return i !== +k; }));
          if (!smallest || b.size < smallest.size){ smallest = b; which = +k; }
        });
        if (!smallest) break;
        rest.splice(which, 1); removed++;
        // one object that makes a difference, or several far ones together
        if (smallest.size > 0 && (smallest.size * 1.4 < size || smallest.size * 3 < best.size)) best = smallest;
        size = smallest.size;
      }
      focus = best;
      if (!(focus.size > 0)) focus.size = 1;
      origin = [0, 1, 2].map(function(a){ return (whole.lo[a] + whole.hi[a]) / 2; });
      if (whole.size > 100 * best.size) origin = middle(best);
      reach = whole.size || 1;
    }
    function middle(b){
      return [0, 1, 2].map(function(a){ return (b.lo[a] + b.hi[a]) / 2; });
    }
    function rebuild(){
      batches.forEach(function(b){ if (gl){ gl.deleteBuffer(b.buf); gl.deleteVertexArray(b.vao); } });
      batches = [];
      var known = {};
      data.items.forEach(function(item){
        if (only && item.n !== only) return;
        var key = item.g + '|' + item.l.join() + '|' + (item.w || 0), b = known[key];
        if (!b){
          b = known[key] = { g: geoms[item.g], looks: item.l, wire: !!item.w, items: [], moves: false };
          batches.push(b);
        }
        b.items.push(item);
        if (item.a !== undefined) b.moves = true;
      });
      measure(); findFocus();
      batches.forEach(function(b){
        b.mats = new Float32Array(12 * b.items.length);
        if (gl) connect(b);
        place(b);
      });
      grid = makeGrid();
    }
    function makeGrid(){
      // lines on the ground for orientation
      var step = Math.pow(10, Math.floor(Math.log10(focus.size))), n = 10;
      if (focus.size / step > 5) step *= 2;
      var m = middle(focus), x = Math.round(m[0]/step)*step, y = Math.round(m[1]/step)*step, co = [];
      for (var i = -n; i <= n; i++)
        co.push(x + i*step, y - n*step, 0, x + i*step, y + n*step, 0,
                x - n*step, y + i*step, 0, x + n*step, y + i*step, 0);
      for (i = 0; i < co.length; i++) co[i] -= origin[i % 3];
      for (i = 2; i < co.length; i += 3) co[i] -= focus.size * 0.002;
      var g = { pos: new Float32Array(co), nor: new Float32Array(co.length), uv: null, count: 0,
                groups: [], index: new Uint32Array(0) };
      g.lines = new Uint32Array(co.length / 3).map(function(_, i){ return i; });
      var b = { g: g, items: [0], mats: new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0]) };
      if (gl){ connect(b); upload(b.buf, b.mats); }
      return b;
    }

    // -- View --
    function basis(){
      var ca = Math.cos(view.az), sa = Math.sin(view.az), ce = Math.cos(view.el), se = Math.sin(view.el);
      return { r: [ca, sa, 0], b: [sa*ce, -ca*ce, se], u: [-sa*se, ca*se, ce] };
    }
    function size(){
      // of the picture on the page
      var w = Math.round(box.clientWidth) || 560;
      return [w, Math.round(Math.max(260, Math.min(480, w * 0.62)))];
    }
    function reset(){
      if (!data) return;
      var c = data.camera;
      view = { az: 0.6, el: 0.42, dist: 1, tan: 0.36, ortho: false };
      if (c){  // from the side of the camera, unless it looks up or straight down
        var el = Math.asin(Math.max(-1, Math.min(1, c.m[10])));
        if (el > 0.02 && el < 1.4){ view.el = Math.max(0.15, el); view.az = Math.atan2(c.m[2], -c.m[6]); }
      }
      var m = middle(focus), b = basis(), aspect = size()[0] / size()[1];
      view.t = m;
      view.dist = 0;
      for (var i = 0; i < 8; i++){
        var p = [0, 1, 2].map(function(a){ return ((i >> a) & 1 ? focus.hi[a] : focus.lo[a]) - m[a]; });
        var x = Math.abs(dot(p, b.r)), y = Math.abs(dot(p, b.u)), z = dot(p, b.b);
        view.dist = Math.max(view.dist, z + 1.06 * Math.max(x / view.tan / aspect, y / view.tan));
      }
      draw();
    }
    function toCamera(){
      var c = data && data.camera;
      if (!c) return;
      var m = middle(focus), p = [c.m[3], c.m[7], c.m[11]], b = [c.m[2], c.m[6], c.m[10]];
      var d = Math.max(-dot([m[0]-p[0], m[1]-p[1], m[2]-p[2]], b), focus.size * 0.05);
      var len = Math.hypot(b[0], b[1], b[2]) || 1;
      b = b.map(function(v){ return v / len; });
      var aspect = size()[0] / size()[1];
      // straight up or down only the direction of "up" gives the angle
      var steep = Math.hypot(b[0], b[1]) < 1e-3;
      view = { el: Math.asin(b[2]), dist: d, ortho: c.ortho,
               az: steep ? Math.atan2(c.m[4], c.m[0]) : Math.atan2(b[0], -b[1]),
               t: [0, 1, 2].map(function(a){ return p[a] - b[a] * d; }),
               tan: c.tan / Math.min(c.aspect, aspect) };
      if (c.ortho) view.tan = c.scale / 2 / Math.min(c.aspect, aspect) / d;
      draw();
    }
    function dot(a, b){ return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]; }
    function projection(aspect){
      // matrix (row by row) from positions relative to the origin to the
      // picture; also the place of the eye
      var b = basis(), t = [0, 1, 2].map(function(a){ return view.t[a] - origin[a]; });
      var eye = [0, 1, 2].map(function(a){ return t[a] + b.b[a] * view.dist; });
      var far = view.dist + 1.2 * (reach + Math.hypot(view.t[0] - origin[0], view.t[1] - origin[1], view.t[2] - origin[2]));
      far = Math.max(far, view.dist + 30 * focus.size);
      var near = Math.max(view.dist * 0.01, (view.dist - reach) * 0.5);
      if (view.ortho) near = -far;
      var fx = 1 / (view.tan * aspect), fy = 1 / view.tan, m;
      var x = b.r.concat(-dot(b.r, eye)), y = b.u.concat(-dot(b.u, eye)), z = b.b.concat(-dot(b.b, eye));
      if (view.ortho){
        fx /= view.dist; fy /= view.dist;
        m = [x.map(function(v){ return v*fx; }), y.map(function(v){ return v*fy; }),
             z.map(function(v, i){ return -2*v/(far-near) - (i === 3 ? (far+near)/(far-near) : 0); }), [0,0,0,1]];
      } else {
        m = [x.map(function(v){ return v*fx; }), y.map(function(v){ return v*fy; }),
             z.map(function(v, i){ return -v*(far+near)/(far-near) - (i === 3 ? 2*far*near/(far-near) : 0); }),
             z.map(function(v){ return -v; })];
      }
      return { m: m, eye: eye, b: b, near: near };
    }

    // -- WebGL --
    var VERTEX = '#version 300 es\n'
      + 'in vec3 p; in vec3 n; in vec2 uv; in vec4 m0; in vec4 m1; in vec4 m2;\n'
      + 'uniform mat4 vp; uniform vec3 eye; uniform vec2 scale; out vec3 at; out vec3 nn; out vec2 tc;\n'
      + 'void main(){ vec4 q = vec4(p, 1.0); vec3 w = vec3(dot(m0, q), dot(m1, q), dot(m2, q));\n'
      + ' at = w - eye; tc = uv * scale;\n'
      + ' nn = vec3(dot(cross(m1.xyz, m2.xyz), n), dot(cross(m2.xyz, m0.xyz), n), dot(cross(m0.xyz, m1.xyz), n));\n'
      + ' gl_Position = vp * vec4(w, 1.0); }';
    var FRAGMENT = '#version 300 es\n'
      + 'precision highp float; in vec3 at; in vec3 nn; in vec2 tc; out vec4 result;\n'
      + 'uniform mat3 cam; uniform vec4 color; uniform vec4 look; uniform int kind; uniform bool ortho; uniform sampler2D tex;\n'
      + 'void main(){\n'
      + ' if (kind == 3){ result = vec4(pow(color.rgb, vec3(0.4545)), color.a); return; }\n'
      + ' vec3 base = color.rgb;\n'
      + ' if (kind > 0){ vec4 t = texture(tex, tc); if (t.a < 0.4) discard; if (kind == 1) base *= t.rgb; }\n'
      + ' vec3 v = ortho ? cam[2] : normalize(-at);\n'
      + ' vec3 g = cross(dFdx(at), dFdy(at)); float len = length(g); g = len > 0.0 ? g / len : v;\n'
      + ' if (dot(g, v) < 0.0) g = -g;\n'
      + ' vec3 n = g;\n'
      + ' if (look.w > 0.5 && dot(nn, nn) > 0.0){ vec3 s = normalize(nn); if (dot(s, g) < 0.0) s = -s; if (dot(s, g) > 0.35) n = s; }\n'
      + ' vec3 l1 = normalize(cam * vec3(-0.5, 0.75, 0.65)); vec3 l2 = normalize(cam * vec3(0.85, 0.1, 0.4));\n'
      + ' float shine = pow(max(dot(n, normalize(l1 + v)), 0.0), mix(140.0, 8.0, look.y)) * mix(0.8, 0.06, look.y);\n'
      + ' float light = 0.2 + 0.16 * (n.z * 0.5 + 0.5) + 0.72 * max(dot(n, l1), 0.0) + 0.2 * max(dot(n, l2), 0.0);\n'
      + ' float rim = pow(1.0 - max(dot(n, v), 0.0), 4.0) * 0.25 * (1.0 - look.y * 0.7);\n'
      + ' vec3 c = base * light * (1.0 - 0.35 * look.x) + mix(vec3(1.0), base * 2.5, look.x) * (shine * (0.35 + look.x) + rim);\n'
      + ' c = mix(c, base * 1.1, look.z);\n'
      + ' result = vec4(pow(min(c, vec3(1.0)), vec3(0.4545)), color.a); }';
    function upload(buf, values){
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, values, gl.STATIC_DRAW);
    }
    function start3d(){
      // false if WebGL 2 does not work here
      if (/[?&]software\b/.test(location.search)) return false;
      try {
        gl = canvas.getContext('webgl2', { antialias: true, alpha: true, premultipliedAlpha: false, preserveDrawingBuffer: true });
        if (!gl) return false;
        prog = gl.createProgram();
        [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]].forEach(function(s){
          var sh = gl.createShader(s[0]);
          gl.shaderSource(sh, s[1]); gl.compileShader(sh);
          if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
          gl.attachShader(prog, sh);
        });
        ['p', 'n', 'uv', 'm0', 'm1', 'm2'].forEach(function(name, i){ gl.bindAttribLocation(prog, i, name); });
        gl.linkProgram(prog);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
        ['vp', 'eye', 'scale', 'cam', 'color', 'look', 'kind', 'ortho', 'tex'].forEach(function(name){
          uni[name] = gl.getUniformLocation(prog, name);
        });
        gl.useProgram(prog);
        gl.enable(gl.DEPTH_TEST);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
        gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
        return true;
      } catch (e){
        if (window.console) console.warn('3D preview without WebGL: ' + e.message);
        return false;
      }
    }
    function newCanvas(software){
      // a canvas can only ever have one kind of context
      if (canvas) box.removeChild(canvas);
      canvas = document.createElement('canvas');
      canvas.id = 'previewCanvas'; canvas.tabIndex = 0;
      canvas.setAttribute('aria-label', '3D preview: drag to orbit, mouse wheel to zoom, arrow keys to rotate');
      canvas.title = 'Drag to orbit · wheel to zoom · Shift+drag to pan';
      box.appendChild(canvas);
      gl = null; prog = null;
      if (software || !start3d()){
        if (gl){ gl = null; newCanvas(true); return; }
        canvas.setAttribute('data-renderer', 'software');
      } else {
        canvas.setAttribute('data-renderer', 'webgl');
        canvas.addEventListener('webglcontextlost', function(e){
          e.preventDefault();
          if (!canvas.isConnected) return;
          newCanvas(true);
          geoms.forEach(function(g){ g.vao = null; });
          if (data){ rebuild(); draw(); }
        });
      }
      listen(canvas);
    }
    function connect(b){
      // the arrays of the geometry and one matrix per copy
      var g = b.g;
      if (!g.bufs){
        g.bufs = {};
        ['pos', 'nor', 'uv'].forEach(function(k){
          if (g[k]){ g.bufs[k] = gl.createBuffer(); upload(g.bufs[k], g[k]); trash.push(g.bufs[k]); }
        });
        gl.bindVertexArray(null);
        g.bufs.index = gl.createBuffer(); trash.push(g.bufs.index);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g.bufs.index);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, g.index, gl.STATIC_DRAW);
      }
      g.vao = true;
      b.vao = gl.createVertexArray(); b.buf = gl.createBuffer();
      gl.bindVertexArray(b.vao);
      [['pos', 0, 3], ['nor', 1, 3], ['uv', 2, 2]].forEach(function(s){
        if (!g.bufs[s[0]]) return;
        gl.bindBuffer(gl.ARRAY_BUFFER, g.bufs[s[0]]);
        gl.enableVertexAttribArray(s[1]);
        gl.vertexAttribPointer(s[1], s[2], gl.FLOAT, false, 0, 0);
      });
      gl.bindBuffer(gl.ARRAY_BUFFER, b.buf);
      for (var k = 0; k < 3; k++){
        gl.enableVertexAttribArray(3 + k);
        gl.vertexAttribPointer(3 + k, 4, gl.FLOAT, false, 48, 16 * k);
        gl.vertexAttribDivisor(3 + k, 1);
      }
      gl.bindVertexArray(null);
    }
    function lineBuffer(g, which){
      var name = which + 'Buffer';
      if (!g[name]){
        g[name] = gl.createBuffer(); trash.push(g[name]);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g[name]);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, which === 'loose' ? g.loose : edgesOf(g), gl.STATIC_DRAW);
      }
      return g[name];
    }
    function texture(image){
      if (image.texture || !image.source) return image.texture;
      var t = image.texture = gl.createTexture();
      trash.push(t);
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.SRGB8_ALPHA8, gl.RGBA, gl.UNSIGNED_BYTE, image.source);
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      return t;
    }
    function draw3d(W, H, dpr){
      var p = projection(W / H), m = p.m, b = p.b;
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0); gl.depthMask(true);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.uniformMatrix4fv(uni.vp, true, [].concat(m[0], m[1], m[2], m[3]));
      gl.uniform3fv(uni.eye, p.eye);
      gl.uniformMatrix3fv(uni.cam, false, [].concat(b.r, b.u, b.b));
      gl.uniform1i(uni.ortho, view.ortho ? 1 : 0);
      gl.enable(gl.BLEND);
      gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1, 1);
      function lines(batch, which, color){
        var g = batch.g, count = (which === 'loose' ? g.loose : edgesOf(g)).length;
        if (!count) return;
        gl.uniform1i(uni.kind, 3); gl.uniform4fv(uni.color, color);
        gl.bindVertexArray(batch.vao);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, lineBuffer(g, which));
        gl.drawElementsInstanced(gl.LINES, count, gl.UNSIGNED_INT, 0, batch.items.length);
      }
      function fill(clear){
        batches.forEach(function(batch){
          if (batch.wire || mode === 1) return;
          batch.g.groups.forEach(function(group){
            var look = lookOf(batch, group.tag), image = batch.g.mask || images[look.t];
            if ((look.a < 0.99) !== clear || look.a < 0.02) return;
            var t = batch.g.uv && image && texture(image), s = look.s || [1, 1];
            gl.bindVertexArray(batch.vao);
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, batch.g.bufs.index);
            if (t) gl.bindTexture(gl.TEXTURE_2D, t);
            gl.uniform2fv(uni.scale, batch.g.mask ? [1, 1] : s);
            gl.uniform1i(uni.kind, batch.g.mask ? 2 : (t ? 1 : 0));
            gl.uniform4f(uni.color, look.c[0], look.c[1], look.c[2], look.a);
            gl.uniform4f(uni.look, look.m, look.r, look.e, group.tag & 1);
            gl.drawElementsInstanced(gl.TRIANGLES, group.count, gl.UNSIGNED_INT, 4 * group.start, batch.items.length);
          });
        });
      }
      fill(false);
      batches.forEach(function(batch){
        if (mode || batch.wire) lines(batch, 'lines', mode === 2 ? [0, 0, 0, 0.55] : WIRE.concat(mode === 1 ? 0.8 : 0.5));
        else if (batch.g.loose) lines(batch, 'loose', lookOf(batch, 0).c.concat(1));
      });
      gl.depthMask(false);
      lines(grid, 'lines', [0.5, 0.55, 0.65, 0.22]);
      fill(true);
      gl.depthMask(true);
      gl.bindVertexArray(null);
    }
    function lookOf(batch, tag){
      return data.looks[batch.looks[Math.min(tag >> 1, batch.looks.length - 1)]];
    }

    // -- Without WebGL --
    function pixels(image){
      // small copy of an image for the renderer below
      if (image.pixels || !image.source) return image.pixels;
      var c = document.createElement('canvas'), s = image.source, x = c.getContext('2d');
      c.width = Math.min(256, s.width); c.height = Math.min(256, s.height);
      x.drawImage(s, 0, 0, c.width, c.height);
      image.pixels = { w: c.width, h: c.height, d: x.getImageData(0, 0, c.width, c.height).data };
      return image.pixels;
    }
    function draw2d(W, H){
      var p = projection(W / H), m = p.m, b = p.b, x = canvas.getContext('2d');
      var picture = x.createImageData(W, H), out = picture.data;
      var depth = new Float32Array(W * H).fill(-1e30);
      function unit(v){ var l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0]/l, v[1]/l, v[2]/l]; }
      function inWorld(v){ return unit([0, 1, 2].map(function(a){ return b.r[a]*v[0] + b.u[a]*v[1] + b.b[a]*v[2]; })); }
      var l1 = inWorld([-0.5, 0.75, 0.65]), l2 = inWorld([0.85, 0.1, 0.4]);
      var gamma = new Uint8Array(1025);
      for (var i = 0; i < 1025; i++) gamma[i] = Math.round(255 * Math.pow(i / 1024, 0.4545));
      function shade(nx, ny, nz, dx, dy, dz){
        // the same light as in the shader, without gloss
        var len = Math.sqrt(nx*nx + ny*ny + nz*nz) || 1;
        if (nx*dx + ny*dy + nz*dz < 0) len = -len;
        nx /= len; ny /= len; nz /= len;
        return 0.24 + 0.16 * (nz * 0.5 + 0.5) + 0.72 * Math.max(0, nx*l1[0] + ny*l1[1] + nz*l1[2])
          + 0.2 * Math.max(0, nx*l2[0] + ny*l2[1] + nz*l2[2]);
      }
      function put(o, c, light, a){
        for (var k = 0; k < 3; k++){
          var v = gamma[Math.min(1024, (c[k] * light * 1024) | 0)];
          out[o + k] = a >= 1 ? v : out[o + k] * (1 - a) + v * a;
        }
        out[o + 3] = Math.max(out[o + 3], 255 * a);
      }
      function corners(batch, k){
        // position in the picture (x, y, 1/w) and in space of all corners
        var pos = batch.g.pos, t = batch.mats, o = 12 * k, n = pos.length / 3;
        var s = new Float32Array(3 * n), w = new Float32Array(3 * n);
        for (var i = 0; i < n; i++){
          var a = pos[3*i], c = pos[3*i+1], d = pos[3*i+2];
          var X = t[o]*a + t[o+1]*c + t[o+2]*d + t[o+3], Y = t[o+4]*a + t[o+5]*c + t[o+6]*d + t[o+7];
          var Z = t[o+8]*a + t[o+9]*c + t[o+10]*d + t[o+11];
          var q = m[3][0]*X + m[3][1]*Y + m[3][2]*Z + m[3][3];
          w[3*i] = X; w[3*i+1] = Y; w[3*i+2] = Z;
          s[3*i] = ((m[0][0]*X + m[0][1]*Y + m[0][2]*Z + m[0][3]) / q * 0.5 + 0.5) * W;
          s[3*i+1] = (0.5 - (m[1][0]*X + m[1][1]*Y + m[1][2]*Z + m[1][3]) / q * 0.5) * H;
          s[3*i+2] = view.ortho ? -(m[2][0]*X + m[2][1]*Y + m[2][2]*Z + m[2][3]) + 2
            : (q > p.near ? 1 / q : -1);
        }
        return { s: s, w: w };
      }
      function triangles(batch, k, group, look){
        var g = batch.g, c = corners(batch, k), s = c.s, w = c.w, t = batch.mats, o = 12 * k;
        var image = g.uv && (g.mask || images[look.t]), pix = image ? pixels(image) : null;
        var ts = g.mask ? [1, 1] : (look.s || [1, 1]), light = [0, 0, 0], ids = [0, 0, 0];
        for (var f = group.start; f < group.start + group.count; f += 3){
          ids[0] = g.index[f]; ids[1] = g.index[f+1]; ids[2] = g.index[f+2];
          var A = 3*ids[0], B = 3*ids[1], C = 3*ids[2];
          var za = s[A+2], zb = s[B+2], zc = s[C+2];
          if (za <= 0 || zb <= 0 || zc <= 0) continue;
          var ax = s[A], ay = s[A+1], bx = s[B], by = s[B+1], cx = s[C], cy = s[C+1];
          var x0 = Math.max(0, Math.ceil(Math.min(ax, bx, cx) - 0.5)), x1 = Math.min(W - 1, Math.floor(Math.max(ax, bx, cx) - 0.5));
          var y0 = Math.max(0, Math.ceil(Math.min(ay, by, cy) - 0.5)), y1 = Math.min(H - 1, Math.floor(Math.max(ay, by, cy) - 0.5));
          if (x0 > x1 || y0 > y1) continue;
          var size = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
          if (!size) continue;
          var ux = w[B]-w[A], uy = w[B+1]-w[A+1], uz = w[B+2]-w[A+2];
          var vx = w[C]-w[A], vy = w[C+1]-w[A+1], vz = w[C+2]-w[A+2];
          var nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
          var dx = b.b[0], dy = b.b[1], dz = b.b[2];
          if (!view.ortho){ dx = p.eye[0]-w[A]; dy = p.eye[1]-w[A+1]; dz = p.eye[2]-w[A+2]; }
          if (nx*dx + ny*dy + nz*dz < 0){ nx = -nx; ny = -ny; nz = -nz; }
          light[0] = light[1] = light[2] = shade(nx, ny, nz, dx, dy, dz);
          if (group.tag & 1) for (var j = 0; j < 3; j++){
            var q = 3*ids[j], a = g.nor[q], d = g.nor[q+1], e = g.nor[q+2];
            var r0 = t[o]*a + t[o+1]*d + t[o+2]*e, r1 = t[o+4]*a + t[o+5]*d + t[o+6]*e, r2 = t[o+8]*a + t[o+9]*d + t[o+10]*e;
            var cosine = (r0*nx + r1*ny + r2*nz) / (Math.hypot(r0, r1, r2) * Math.hypot(nx, ny, nz) || 1);
            if (cosine < 0){ r0 = -r0; r1 = -r1; r2 = -r2; cosine = -cosine; }
            if (cosine > 0.35) light[j] = shade(r0, r1, r2, nx, ny, nz);
          }
          for (var y = y0; y <= y1; y++) for (var xx = x0; xx <= x1; xx++){
            var wa = ((bx - xx - 0.5) * (cy - y - 0.5) - (by - y - 0.5) * (cx - xx - 0.5)) / size;
            var wb = ((cx - xx - 0.5) * (ay - y - 0.5) - (cy - y - 0.5) * (ax - xx - 0.5)) / size;
            var wc = 1 - wa - wb;
            if (wa < 0 || wb < 0 || wc < 0) continue;
            var z = wa*za + wb*zb + wc*zc, at = y * W + xx;
            if (z <= depth[at]) continue;
            var color = look.c;
            if (pix){
              var tu = (wa*za*g.uv[2*ids[0]] + wb*zb*g.uv[2*ids[1]] + wc*zc*g.uv[2*ids[2]]) / z * ts[0];
              var tv = (wa*za*g.uv[2*ids[0]+1] + wb*zb*g.uv[2*ids[1]+1] + wc*zc*g.uv[2*ids[2]+1]) / z * ts[1];
              var px = Math.min(pix.w - 1, ((tu - Math.floor(tu)) * pix.w) | 0);
              var py = Math.min(pix.h - 1, ((1 - tv + Math.floor(tv)) * pix.h) | 0);
              var pp = 4 * (py * pix.w + px);
              if (pix.d[pp + 3] < 100) continue;
              if (!g.mask) color = [0, 1, 2].map(function(k){ return look.c[k] * Math.pow(pix.d[pp + k] / 255, 2.2); });
            }
            if (look.a >= 0.99) depth[at] = z;
            put(4 * at, color, look.e + (1 - look.e) * (wa*light[0] + wb*light[1] + wc*light[2]), look.a);
          }
        }
      }
      function lines(batch, list, color, a){
        for (var k = 0; k < batch.items.length; k++){
          var s = corners(batch, k).s;
          for (var i = 0; i < list.length; i += 2){
            var A = 3*list[i], B = 3*list[i+1];
            if (s[A+2] <= 0 || s[B+2] <= 0) continue;
            var dx = s[B]-s[A], dy = s[B+1]-s[A+1], n = Math.min(4000, Math.ceil(Math.max(Math.abs(dx), Math.abs(dy)))) || 1;
            for (var j = 0; j <= n; j++){
              var X = Math.floor(s[A] + dx*j/n), Y = Math.floor(s[A+1] + dy*j/n);
              if (X < 0 || Y < 0 || X >= W || Y >= H) continue;
              if ((s[A+2] + (s[B+2]-s[A+2])*j/n) * 1.002 >= depth[Y*W + X]) put(4*(Y*W + X), color, 1, a);
            }
          }
        }
      }
      function fill(clear){
        if (mode === 1) return;
        batches.forEach(function(batch){
          if (!batch.wire) batch.g.groups.forEach(function(group){
            var look = lookOf(batch, group.tag);
            if ((look.a < 0.99) !== clear || look.a < 0.02) return;
            for (var k = 0; k < batch.items.length; k++) triangles(batch, k, group, look);
          });
        });
      }
      fill(false);
      batches.forEach(function(batch){
        if (mode || batch.wire) lines(batch, edgesOf(batch.g), mode === 2 ? [0, 0, 0] : WIRE, mode === 2 ? 0.55 : 0.8);
        else if (batch.g.loose) lines(batch, batch.g.loose, lookOf(batch, 0).c, 1);
      });
      lines(grid, grid.g.lines, [0.5, 0.55, 0.65], 0.22);
      fill(true);
      x.putImageData(picture, 0, 0);
    }

    // -- Drawing and input --
    function draw(){
      if (queued || !data || !view) return;
      queued = true;
      requestAnimationFrame(function(){
        queued = false;
        if (!data || !view) return;
        var W = size()[0], H = size()[1];
        var dpr = gl ? Math.min(window.devicePixelRatio || 1, 2) : 1;
        canvas.style.height = H + 'px';
        if (canvas.width !== Math.round(W * dpr)) canvas.width = Math.round(W * dpr);
        if (canvas.height !== Math.round(H * dpr)) canvas.height = Math.round(H * dpr);
        if (gl) draw3d(W, H, dpr); else draw2d(W, H);
      });
    }
    function zoom(f){
      view.dist = Math.max(focus.size * 0.002, Math.min((reach + focus.size) * 20, view.dist * f));
    }
    function pan(dx, dy){
      var b = basis(), k = 2 * view.tan * view.dist / size()[1];
      view.t = view.t.map(function(v, a){ return v - b.r[a]*dx*k + b.u[a]*dy*k; });
    }
    function turn(dx, dy){
      view.az -= dx; view.el = Math.max(-1.57, Math.min(1.57, view.el + dy));
    }
    function listen(cv){
      var fingers = {}, last = null, gap = 0, panning = false;
      function at(e){ var r = cv.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
      function state(){
        // centre of all fingers and the distance between two
        var p = Object.keys(fingers).map(function(k){ return fingers[k]; }), n = p.length;
        if (!n) return null;
        gap = n > 1 ? Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) : 0;
        return { n: n, x: p.reduce(function(s, q){ return s + q.x / n; }, 0), y: p.reduce(function(s, q){ return s + q.y / n; }, 0) };
      }
      cv.addEventListener('contextmenu', function(e){ e.preventDefault(); });
      cv.addEventListener('pointerdown', function(e){
        try { cv.setPointerCapture(e.pointerId); } catch (err) {}
        fingers[e.pointerId] = at(e);
        panning = !!(e.shiftKey || e.button === 1 || e.button === 2);
        last = state();
      });
      cv.addEventListener('pointermove', function(e){
        if (!fingers[e.pointerId] || !view) return;
        var before = gap;
        fingers[e.pointerId] = at(e);
        var now = state();
        if (last && last.n === now.n){
          if (now.n > 1){ pan(now.x - last.x, now.y - last.y); if (before && gap) zoom(before / gap); }
          else if (panning) pan(now.x - last.x, now.y - last.y);
          else turn((now.x - last.x) * 0.01, (now.y - last.y) * 0.01);
        }
        last = now;
        draw();
      });
      ['pointerup', 'pointercancel'].forEach(function(name){
        cv.addEventListener(name, function(e){ delete fingers[e.pointerId]; last = state(); });
      });
      cv.addEventListener('wheel', function(e){
        if (!view) return;
        e.preventDefault();
        zoom(Math.exp(Math.max(-60, Math.min(60, e.deltaY * (e.deltaMode ? 20 : 1))) * 0.004)); draw();
      }, { passive: false });
      cv.addEventListener('dblclick', reset);
      cv.addEventListener('keydown', function(e){
        if (!view || e.ctrlKey || e.metaKey || e.altKey) return;
        var keys = { ArrowLeft: function(){ turn(0.12, 0); }, ArrowRight: function(){ turn(-0.12, 0); },
                     ArrowUp: function(){ turn(0, 0.12); }, ArrowDown: function(){ turn(0, -0.12); },
                     '+': function(){ zoom(0.87); }, '=': function(){ zoom(0.87); },
                     '-': function(){ zoom(1.15); }, '0': reset };
        if (!keys[e.key]) return;
        e.preventDefault(); keys[e.key](); draw();
      });
    }
    window.addEventListener('resize', draw);

    return {
      load: function(scene){
        // false if the browser cannot show the scene
        if (gl) trash.forEach(function(t){
          if (gl.isBuffer(t)) gl.deleteBuffer(t); else gl.deleteTexture(t);
        });
        trash = [];
        if (grid && gl) gl.deleteVertexArray(grid.vao);
        batches.forEach(function(b){ if (gl){ gl.deleteBuffer(b.buf); gl.deleteVertexArray(b.vao); } });
        batches = []; grid = null; data = null; view = null; only = ''; frame = -1;
        if (!scene) return false;
        if (!canvas) newCanvas(false);
        geoms = scene.geoms.map(makeGeom);
        images = scene.images.map(function(url){
          var image = { source: null, texture: null }, img = new Image();
          img.onload = function(){
            var c = document.createElement('canvas'), k = Math.min(1, 2048 / Math.max(img.width, img.height));
            c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k));
            c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
            image.source = c; draw();
          };
          img.src = url;
          return image;
        });
        data = scene;
        if (scene.anim) scene.moved = decode(scene.anim.m, Float32Array);
        rebuild();
        return true;
      },
      show: function(name){ only = name || ''; rebuild(); reset(); },
      setFrame: function(i){
        if (!data || !data.anim || i === frame) return;
        frame = i;
        geoms.forEach(function(g){ if (g.skin) bend(g, i); });
        batches.forEach(function(b){ if (b.moves) place(b); });
        draw();
      },
      setMode: function(m){ mode = m; draw(); },
      reset: reset, toCamera: toCamera, redraw: draw
    };
  })();
  var sceneNow = null, animIdx = 0, animPos = 0, animPlaying = false, animLastTs = 0, viewMode = 0;
  function setupPreview(scene){
    setAnimPlaying(false);
    sceneNow = scene || null;
    var card = document.getElementById('previewCard');
    card.style.display = scene ? 'block' : 'none';
    try {
      if (!viewer.load(scene)) return;
    } catch (e){
      card.style.display = 'none';
      setError('The 3D preview could not be shown: ' + e.message);
      return;
    }
    var sel = document.getElementById('previewSel'), names = {};
    sel.innerHTML = '';
    [''].concat(scene.items.map(function(i){ return i.n; })).forEach(function(name){
      if (names[name] || sel.options.length > 1000) return;
      names[name] = true;
      var op = document.createElement('option');
      op.value = name; op.textContent = name || 'Whole scene';
      sel.appendChild(op);
    });
    document.getElementById('cameraBtn').style.display = scene.camera ? '' : 'none';
    document.getElementById('previewInfo').textContent = fmt(scene.items.length) + ' objects · '
      + fmt(scene.vertices) + ' vertices · ' + fmt(scene.faces) + ' faces';
    var notes = scene.notes || [];
    document.getElementById('previewNotes').textContent = notes.length
      ? 'Simplified or missing in this preview, not in the script: ' + notes.join(' · ') : '';
    var anim = scene.anim;
    document.getElementById('animControls').style.display = anim ? 'flex' : 'none';
    if (anim){
      document.getElementById('animSlider').max = anim.count - 1;
      setAnimFrame(Math.round((anim.now - anim.start) / anim.step));
    }
    viewer.show('');
  }
  // ---- Animation of the preview ----
  function setAnimFrame(idx){
    var anim = sceneNow && sceneNow.anim;
    if (!anim) return;
    animIdx = Math.max(0, Math.min(anim.count - 1, idx));
    viewer.setFrame(animIdx);
    document.getElementById('animSlider').value = animIdx;
    document.getElementById('animLabel').textContent = 'Frame ' + (anim.start + animIdx * anim.step)
      + ' / ' + (anim.start + (anim.count - 1) * anim.step);
  }
  function animLoop(ts){
    var anim = sceneNow && sceneNow.anim;
    if (!animPlaying || !anim) return;
    if (animLastTs) animPos += (ts - animLastTs) / 1000 * anim.fps / anim.step;
    animLastTs = ts;
    if (animPos >= anim.count) animPos %= anim.count;
    if (Math.floor(animPos) !== animIdx) setAnimFrame(Math.floor(animPos));
    requestAnimationFrame(animLoop);
  }
  function setAnimPlaying(p){
    if (p === animPlaying) return;
    animPlaying = p;
    document.getElementById('animPlayBtn').textContent = p ? '\u275a\u275a Pause' : '\u25b6 Play';
    if (p){ animLastTs = 0; animPos = animIdx; requestAnimationFrame(animLoop); }
  }
  document.getElementById('animPlayBtn').addEventListener('click', function(){ setAnimPlaying(!animPlaying); });
  document.getElementById('animSlider').addEventListener('input', function(){
    setAnimFrame(parseInt(this.value, 10) || 0);
    animPos = animIdx;
  });
  function loadSettings(){
    try {
      var s = JSON.parse(localStorage.getItem('btc-settings') || '{}');
      ['mode','preset'].forEach(function(id){ var el = document.getElementById(id); if (el && s[id]) el.value = s[id]; });
      ['optGeometry','optReduce','optSaveBlend','optWeld','optAnimation','optNodes','optTexts','optUVs','optImages','optComments','optMaxOut'].forEach(function(id){ var el = document.getElementById(id); if (el && typeof s[id] === 'boolean') el.checked = s[id]; });
      var tv = document.getElementById('optTarget'); if (tv && s.optTarget) tv.value = s.optTarget;
    } catch (e) {}
  }
  function saveSettings(){
    try {
      var s = {};
      ['mode','preset'].forEach(function(id){ s[id] = document.getElementById(id).value; });
      ['optGeometry','optReduce','optSaveBlend','optWeld','optAnimation','optNodes','optTexts','optUVs','optImages','optComments','optMaxOut'].forEach(function(id){ s[id] = document.getElementById(id).checked; });
      s.optTarget = document.getElementById('optTarget').value;
      localStorage.setItem('btc-settings', JSON.stringify(s));
    } catch (e) {}
  }
  loadSettings();
  ['mode','preset','optGeometry','optReduce','optSaveBlend','optWeld','optAnimation','optNodes','optTexts','optUVs','optImages','optComments','optMaxOut','optTarget'].forEach(function(id){
    var el = document.getElementById(id);
    if (el) el.addEventListener('change', saveSettings);
  });
  document.getElementById('previewSel').addEventListener('change', function(){ viewer.show(this.value); });
  document.getElementById('resetViewBtn').addEventListener('click', viewer.reset);
  document.getElementById('cameraBtn').addEventListener('click', viewer.toCamera);
  document.getElementById('wireBtn').addEventListener('click', function(){
    viewMode = (viewMode + 1) % 3;
    viewer.setMode(viewMode);
    this.textContent = ['Wireframe', 'Solid + wire', 'Solid'][viewMode];
  });
  document.getElementById('preset').addEventListener('change', function(){
    var v = this.value;
    function set(id, val){ document.getElementById(id).checked = val; }
    if (v === 'geo'){
      set('optGeometry', true); set('optAnimation', false); set('optNodes', false);
      set('optTexts', false); set('optUVs', false); set('optImages', false);
    } else if (v === 'mini'){
      set('optGeometry', true); set('optAnimation', false); set('optNodes', false);
      set('optTexts', false); set('optUVs', false); set('optImages', true);
    } else {
      set('optGeometry', true); set('optAnimation', true); set('optNodes', true);
      set('optTexts', true); set('optUVs', true); set('optImages', true);
    }
  });
  document.getElementById('checkBtn').addEventListener('click', function(){
    if (!currentCode) return;
    statusEl.textContent = 'Checking code …';
    fetch('/api/check', {method: 'POST', headers: {'Content-Type': 'text/plain'}, body: currentCode})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if (j.ok){ statusEl.textContent = 'Code check OK ✓ (valid syntax)'; }
        else { statusEl.textContent = ''; setError('Code check: ' + (j.error || 'Error')); }
      })
      .catch(function(e){ statusEl.textContent = ''; setError('Check failed: ' + e.message); });
  });

  drop.addEventListener('click', function(){ fileInp.click(); });
  drop.addEventListener('keydown', function(e){ if (e.key === 'Enter' || e.key === ' '){ e.preventDefault(); fileInp.click(); } });
  fileInp.addEventListener('change', function(){ if (fileInp.files.length) selectFiles([].slice.call(fileInp.files)); });
  ['dragenter','dragover'].forEach(function(ev){ drop.addEventListener(ev, function(e){ e.preventDefault(); drop.classList.add('over'); }); });
  ['dragleave','drop'].forEach(function(ev){ drop.addEventListener(ev, function(e){ e.preventDefault(); drop.classList.remove('over'); }); });
  drop.addEventListener('drop', function(e){
    var fs = e.dataTransfer.files && [].slice.call(e.dataTransfer.files);
    if (fs && fs.length) selectFiles(fs);
  });
  convertBtn.addEventListener('click', function(){
    if (pendingFiles.length && !running) runBatch(pendingFiles);
  });

  var copyBtn = document.getElementById('copyBtn');
  function fallbackCopy(){
    var ta = document.createElement('textarea');
    ta.value = currentCode; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch(e){}
    document.body.removeChild(ta);
  }
  function copyCode(){
    if (!currentCode) return;
    function done(){
      var old = copyBtn.textContent;
      copyBtn.textContent = 'Copied ✓';
      setTimeout(function(){ copyBtn.textContent = old; }, 1600);
    }
    if (navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(currentCode).then(done, function(){ fallbackCopy(); done(); });
    } else { fallbackCopy(); done(); }
  }
  copyBtn.addEventListener('click', copyCode);
  document.addEventListener('keydown', function(e){
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter'){ e.preventDefault(); copyCode(); }
  });
  function saveBlob(blob, name){
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name; a.click();
    setTimeout(function(){ URL.revokeObjectURL(a.href); }, 2000);
  }
  var _crcTable = null;
  function crc32bytes(bytes){
    if (!_crcTable){
      _crcTable = [];
      for (var n = 0; n < 256; n++){
        var c = n;
        for (var k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
        _crcTable[n] = c >>> 0;
      }
    }
    var crc = 0xFFFFFFFF;
    for (var i = 0; i < bytes.length; i++) crc = _crcTable[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
    return (crc ^ 0xFFFFFFFF) >>> 0;
  }
  function makeZip(files){
    var chunks = [], central = [], offset = 0;
    var enc = new TextEncoder();
    files.forEach(function(f){
      var data = enc.encode(f.data);
      var nameBytes = enc.encode(f.name);
      var crc = crc32bytes(data);
      var lh = new DataView(new ArrayBuffer(30));
      lh.setUint32(0, 0x04034b50, true); lh.setUint16(4, 20, true);
      lh.setUint16(6, 0x0800, true); lh.setUint16(8, 0, true);
      lh.setUint32(14, crc, true);
      lh.setUint32(18, data.length, true); lh.setUint32(22, data.length, true);
      lh.setUint16(26, nameBytes.length, true);
      chunks.push(new Uint8Array(lh.buffer), nameBytes, data);
      var ch = new DataView(new ArrayBuffer(46));
      ch.setUint32(0, 0x02014b50, true); ch.setUint16(4, 20, true); ch.setUint16(6, 20, true);
      ch.setUint16(8, 0x0800, true); ch.setUint16(10, 0, true);
      ch.setUint32(16, crc, true);
      ch.setUint32(20, data.length, true); ch.setUint32(24, data.length, true);
      ch.setUint16(28, nameBytes.length, true);
      ch.setUint32(42, offset, true);
      central.push(new Uint8Array(ch.buffer), nameBytes);
      offset += 30 + nameBytes.length + data.length;
    });
    var centralSize = central.reduce(function(s, c){ return s + c.length; }, 0);
    var endr = new DataView(new ArrayBuffer(22));
    endr.setUint32(0, 0x06054b50, true);
    endr.setUint16(8, files.length, true); endr.setUint16(10, files.length, true);
    endr.setUint32(12, centralSize, true); endr.setUint32(16, offset, true);
    return new Blob(chunks.concat(central, [new Uint8Array(endr.buffer)]), {type: 'application/zip'});
  }
  document.getElementById('dlBtn').addEventListener('click', function(){
    var names = Object.keys(batchCodes);
    if (!names.length && currentCode){
      names = [currentFile ? currentFile.name : 'blend_code.blend'];
      batchCodes[names[0]] = currentCode;
    }
    if (!names.length) return;
    if (names.length === 1){
      saveBlob(new Blob([batchCodes[names[0]]], {type: 'text/x-python'}),
               names[0].replace(/\.blend$/i, '') + '.py');
    } else {
      var files = names.map(function(n){
        return {name: n.replace(/\.blend$/i, '') + '.py', data: batchCodes[n]};
      });
      saveBlob(makeZip(files), 'blend_code_files.zip');
    }
  });
})();
</script>
</body>
</html>'''




# ======================================================================
def _sys_ram_mb():
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    try:
        import ctypes as _ct

        class _MS(_ct.Structure):
            _fields_ = [("dwLength", _ct.c_ulong), ("dwMemoryLoad", _ct.c_ulong),
                        ("ullTotalPhys", _ct.c_ulonglong), ("ullAvailPhys", _ct.c_ulonglong),
                        ("ullTotalPageFile", _ct.c_ulonglong), ("ullAvailPageFile", _ct.c_ulonglong),
                        ("ullTotalVirtual", _ct.c_ulonglong), ("ullAvailVirtual", _ct.c_ulonglong),
                        ("ullAvailExtendedVirtual", _ct.c_ulonglong)]

        _m = _MS()
        _m.dwLength = _ct.sizeof(_m)
        if _ct.windll.kernel32.GlobalMemoryStatusEx(_ct.byref(_m)):
            return int(_m.ullTotalPhys) // (1024 * 1024)
    except Exception:
        pass
    try:
        import subprocess as _sp
        return int(_sp.check_output(["sysctl", "-n", "hw.memsize"],
                                     timeout=5).decode().strip()) // (1024 * 1024)
    except Exception:
        return None


def _sys_cpu_name():
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    try:
        import platform as _pf
        return _pf.processor() or _pf.machine() or "unknown"
    except Exception:
        return "unknown"


def _sys_gpu():
    try:
        import subprocess as _sp
        _o = _sp.check_output(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total",
             "--format=csv,noheader"], timeout=8).decode("utf-8", "ignore").strip()
        return _o.splitlines()[0] if _o else None
    except Exception:
        return None


def _run_benchmark():
    """System check: hardware and timings of the converter (mostly CPU).

    Returns (text report, timings dict). The converter does not use the
    GPU; it is only reported.
    """
    import platform as _pf
    import time as _time

    _L = []
    _data = {}

    def _sec(title):
        _L.append("")
        _L.append("== " + title + " ==")

    def _timed(label, fn):
        _t0 = _time.perf_counter()
        try:
            _r = fn()
        except Exception as _e:
            _L.append("%s: FAILED (%s)" % (label, _e))
            _data[label] = None
            return None
        _dt = _time.perf_counter() - _t0
        _data[label] = round(_dt, 3)
        _L.append("%s: %.2f s" % (label, _dt))
        return _r

    _L.append("Blend -> Code System Check")
    _L.append("Date: " + _time.strftime("%Y-%m-%d %H:%M:%S"))
    _sec("System")
    _ram = _sys_ram_mb()
    _gpu = _sys_gpu()
    _L.append("OS:            " + _pf.platform())
    _L.append("Python:        " + sys.version.split()[0])
    _L.append("CPU:           " + _sys_cpu_name())
    _L.append("CPU threads:   " + str(os.cpu_count() or "?"))
    _L.append("RAM total:     " + (("%d MB" % _ram) if _ram else "unknown"))
    _L.append("GPU:           " + (_gpu if _gpu else "not detected (not used by the converter)"))
    try:
        import zstandard as _zs
        _L.append("zstandard:     installed (%s)" % getattr(_zs, "__version__", "?"))
    except Exception:
        _L.append("zstandard:     not installed (built-in pure-Python decoder active)")
    _L.append("Max upload:    %d MB (env BLEND2CODE_MAX_INPUT_MB)" % (_SINGLE_MAX_UPLOAD // (1024 * 1024)))
    _L.append("3D preview:    up to %d faces (env BLEND2CODE_PREVIEW_MAX_FACES)"
              % _env_int("BLEND2CODE_PREVIEW_MAX_FACES", ScenePreview.MAX_FACES))

    _sec("Converter benchmark (demo file)")
    _demo = None
    try:
        _here = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        _here = "."
    for _cand in (os.path.join(_here, "demo.blend"),):
        try:
            with open(_cand, "rb") as _fh:
                _demo = _fh.read()
            break
        except Exception:
            continue
    if _demo:
        _a = _timed("Analyze demo (incl. preview)", lambda: analyze_blend(_demo, filename="demo.blend"))
        if _a:
            _L.append("  demo: %s objects, %s vertices (file declares %s)"
                      % (_a.get("objects"), (_a.get("scene_preview") or {}).get("vertices"), _a.get("vertices")))
        _c1 = _timed("Export demo - Everything", lambda: export_blend_to_code(
            _demo, filename="demo.blend", options={"comments": False, "max_output_mb": 0}))
        if _c1:
            _L.append("  output: %d chars" % len(_c1[0]))
        _c2 = _timed("Export demo - Compact", lambda: export_blend_to_code(
            _demo, filename="demo.blend", options={"kompakt": True, "max_output_mb": 0}))
        if _c2:
            _L.append("  output: %d chars" % len(_c2[0]))
    else:
        _L.append("  demo timings skipped (no demo.blend found next to main.py)")

    _sec("Synthetic stress (201x201 grid, 40,401 verts / 40,000 faces)")
    _gv = [(x * 0.1, y * 0.1, 0.0) for y in range(201) for x in range(201)]
    _gp = []
    for _y in range(200):
        for _x in range(200):
            _a0 = _y * 201 + _x
            _gp.append([_a0, _a0 + 1, _a0 + 202, _a0 + 201])
    _gm = [0] * len(_gp)
    _exp = BlendExporter.__new__(BlendExporter)
    _timed("Preview downsample -> 2,000 verts",
           lambda: _exp._preview_downsample(_gv, _gp, _gm, 2000))
    _timed("Decimate -> 4,000 verts",
           lambda: _decimate_geometry(_gv, _gp, _gm, None, [], 4000))
    try:
        import zstandard as _z2
        _blob = (b"blend-benchmark" * 600000)
        _comp = _z2.compress(_blob)

        def _zz():
            return _z2.decompress(_comp)

        _timed("zstandard decompress (9 MB, module)", _zz)
    except Exception:
        _L.append("zstandard decompress: skipped (module not installed)")

    try:
        import resource as _res
        _rss = _res.getrusage(_res.RUSAGE_SELF).ru_maxrss
        _L.append("")
        _L.append("Peak RSS so far: %s" % (("%d MB" % (_rss // 1024)) if _rss else "unknown"))
    except Exception:
        pass

    _sec("Interpretation")
    _L.append("- Conversion is CPU-bound (pure Python parsing/geometry).")
    _L.append("- The GPU is NOT used by the converter; Blender itself uses")
    _L.append("  your GPU when you render the rebuilt scene.")
    _L.append("- More CPU threads/RAM help mainly on very large files")
    _L.append("  (the pure-Python zstd fallback is the slowest part there).")
    _L.append("")
    _L.append("Report generated by Blend -> Code (main.py).")
    return "\n".join(_L) + "\n", _data


# Web server (part of the all-in-one file)
# ======================================================================
import webbrowser as _webbrowser
import urllib.parse as _urlparse
from http.server import BaseHTTPRequestHandler as _BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

_SINGLE_MAX_UPLOAD = max(1024 * 1024, _env_int("BLEND2CODE_MAX_INPUT_MB", 1024) * 1024 * 1024)
_SINGLE_LOCK = threading.Lock()
_JOBS = {}
_JOBS_LOCK = threading.Lock()
_LOCAL_NAMES = ("127.0.0.1", "localhost", "::1")


def _job_update(job_id, **kw):
    with _JOBS_LOCK:
        _j = _JOBS.get(job_id)
        if _j is not None:
            _j.update(kw)


def _convert_worker(job_id, data, filename, options):
    def _prog(pct, label):
        with _JOBS_LOCK:
            _j = _JOBS.get(job_id)
            if _j is not None:
                _np = int(pct)
                if _np > _j.get("progress", 0):
                    _j["progress"] = min(100, _np)
                _j["stage"] = label
    try:
        with _SINGLE_LOCK:
            code, stats = export_blend_to_code(
                data, filename=filename, options=options, progress=_prog)
        _warn = stats.pop("warnings", [])
        _job_update(job_id, state="done", progress=100, stage="Done",
                    code=code, stats=stats, warnings=_warn)
    except BlendExportError as e:
        _job_update(job_id, state="error", error=str(e))
    except Exception as e:
        import traceback
        traceback.print_exc()
        _job_update(job_id, state="error",
                    error=f"Unexpected error while reading the file: {e}")


_SINGLE_MODES = {"alles": 100000000, "mittel": 25000, "kompakt": 6000, "rekonstruktiv": 100000000}


class _ThreadingHTTPServer(ThreadingHTTPServer):
    # On Windows this option lets two servers share a port, and requests
    # reach only one of them
    allow_reuse_address = os.name != "nt"


class _SingleHandler(_BaseHTTPRequestHandler):
    server_version = "BlendToCode"
    protocol_version = "HTTP/1.1"
    timeout = 60  # seconds without any data

    def _allowed(self):
        """Refuse requests that other web sites make through the browser."""
        host = self.headers.get("Host") or ""
        name = (_urlparse.urlsplit("//" + host).hostname or "").lower()
        origin = self.headers.get("Origin")
        if (getattr(self.server, "local_only", True)
                and name not in _LOCAL_NAMES) or (
                origin and _urlparse.urlsplit(origin).netloc != host):
            self._refuse(403, "Not allowed from this address.")
            return False
        return True

    def _refuse(self, status, message, unread=0):
        """Error reply. Reads the rest of the upload first, otherwise the
        browser shows a connection error instead of the message."""
        try:
            while unread > 0:
                chunk = self.rfile.read(min(1024 * 1024, unread))
                if not chunk:
                    break
                unread -= len(chunk)
        except OSError:
            pass
        self.close_connection = True
        self._send_json(status, {"error": message})

    def _body(self, empty):
        """The uploaded data; None if an error was sent."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0:
            self._refuse(400, empty)
            return None
        if length > _SINGLE_MAX_UPLOAD:
            self._refuse(413, "File too large (max. "
                         f"{_SINGLE_MAX_UPLOAD // (1024 * 1024)} MB).", length)
            return None
        try:
            data = self.rfile.read(length)
        except OSError:
            data = b""
        if len(data) < length:
            self._refuse(400, "The upload is incomplete.")
            return None
        return data

    def _filename(self):
        name = _urlparse.unquote(self.headers.get("X-Filename") or "")
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(c for c in name if c.isprintable())[:200]
        return name or "scene.blend"

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        _enc = ""
        try:
            if (len(body) > 4096
                    and "gzip" in (self.headers.get("Accept-Encoding") or "")
                    and (ctype.startswith("text/") or "json" in ctype)):
                import gzip as _gz
                body = _gz.compress(body, 6)
                _enc = "gzip"
        except Exception:
            pass
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if _enc:
            self.send_header("Content-Encoding", _enc)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False))

    def log_message(self, fmt, *args):
        sys.stderr.write("[server] %s\n" % (fmt % args))

    def do_GET(self):
        if not self._allowed():
            return
        parsed = _urlparse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/", "/index.html"):
            self._send(200, INDEX_HTML, "text/html; charset=utf-8")
            return
        if path == "/api/convert/status":
            _qs = _urlparse.parse_qs(parsed.query)
            _jid = (_qs.get("id", [""])[0] if _qs.get("id") else "")
            with _JOBS_LOCK:
                _job = _JOBS.get(_jid)
                _res = dict(_job) if _job else None
            if _res is None:
                self._send_json(404, {"error": "Unknown job."})
            else:
                self._send_json(200, _res)
            return
        if path == "/api/benchmark" and self.command == "GET":
            try:
                with _SINGLE_LOCK:
                    _txt, _data = _run_benchmark()
                self._send_json(200, {"text": _txt, "timings": _data})
            except Exception as _e:
                self._send_json(500, {"error": "Benchmark failed: %s" % _e})
            return
        if path == "/api/health":
            self._send_json(200, {"ok": True})
            return
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        self._send_json(404, {"error": "Not found."})

    do_HEAD = do_GET

    def do_POST(self):
        if not self._allowed():
            return
        parsed = _urlparse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if path not in ("/api/check", "/api/analyze", "/api/convert",
                        "/api/parse"):
            try:
                unread = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                unread = 0
            self._refuse(404, "Unknown endpoint.",
                         unread)
            return
        if path == "/api/check":
            data = self._body("No code received.")
            if data is None:
                return
            try:
                compile(data.decode("utf-8"), "<code>", "exec")
                self._send_json(200, {"ok": True})
            except SyntaxError as e:
                self._send_json(200, {"ok": False, "error":
                                      f"Syntax error in line {e.lineno}: {e.msg}"})
            except Exception as e:
                self._send_json(200, {"ok": False, "error": str(e)})
            return
        data = self._body("No file received. Please select a .blend file.")
        if data is None:
            return
        filename = self._filename()
        if path == "/api/analyze":
            try:
                with _SINGLE_LOCK:
                    _res = analyze_blend(data, filename=filename)
                self._send_json(200, _res)
            except BlendExportError as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": f"Analysis failed: {e}"})
            return
        qs = _urlparse.parse_qs(parsed.query)

        def q(name, default):
            v = qs.get(name, [default])
            return v[0] if v else default

        mode = q("mode", "alles")
        if mode not in _SINGLE_MODES:
            mode = "alles"
        options = {
            "max_verts": _SINGLE_MODES[mode],
            "preview": path == "/api/convert",
            "rekonstruktiv": mode == "rekonstruktiv",
            "kompakt": mode == "kompakt",
            "comments": q("comments", "0") == "1",
            "embed_geometry": q("geometry", "1") == "1",
            "include_texts": q("texts", "1") == "1",
            "include_animation": q("animation", "1") == "1",
            "include_nodes": q("nodes", "1") == "1",
            "include_uvs": q("uvs", "1") == "1",
            "embed_images": q("images", "1") == "1",
            "auto_reduce": q("reduce", "1") == "1",
            "save_blend": q("saveblend", "0") == "1",
            "target_verts": int(q("targetverts", "0")) if str(q("targetverts", "0")).isdigit() else 0,
            "max_output_mb": int(q("maxoutputmb", "25")) if str(q("maxoutputmb", "25")).isdigit() else 25,
            "weld": q("weld", "0") == "1",
            "jobs": int(q("jobs", "0")) if str(q("jobs", "0")).isdigit() and int(q("jobs", "0")) > 0 else 0,
        }
        if path == "/api/convert":
            _jid = secrets.token_urlsafe(16)
            with _JOBS_LOCK:
                # Results stay in memory: keep the latest ones only
                _finished = [k for k, v in _JOBS.items()
                             if v.get("state") != "running"]
                for _k in _finished[:-7]:
                    del _JOBS[_k]
                _JOBS[_jid] = {"state": "running", "progress": 1,
                               "stage": "Waiting"}
            _t = threading.Thread(target=_convert_worker,
                                  args=(_jid, data, filename, options),
                                  daemon=True)
            _t.start()
            self._send_json(200, {"job": _jid})
            return
        try:
            with _SINGLE_LOCK:
                code, stats = export_blend_to_code(data, filename=filename, options=options)
            self._send_json(200, {"code": code, "stats": stats,
                                   "warnings": stats.pop("warnings", [])})
        except BlendExportError as e:
            self._send_json(400, {"error": str(e)})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._send_json(500, {"error": f"Unexpected error while reading the file: {e}"})


def _install_zstandard():
    """Install the optional package 'zstandard' into this Python."""
    import subprocess
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "zstandard"],
        capture_output=True, text=True)
    if result.returncode:
        reason = (result.stderr.strip().splitlines() or ["unknown error"])[-1]
        print(f"zstandard could not be installed: {reason}\n"
              "Continuing with the built-in decoder.", file=sys.stderr)


def _single_serve(host="127.0.0.1", port=8000, open_browser=True):
    srv = None
    for cand in range(port, min(port + 21, 65536)):
        try:
            srv = _ThreadingHTTPServer((host, cand), _SingleHandler)
            break
        except OSError as e:
            error = e
            # Windows reports a port in exclusive use as "no access"
            busy = (errno.EADDRINUSE, errno.EACCES) if os.name == "nt" \
                else (errno.EADDRINUSE,)
            if e.errno not in busy:
                break
    if srv is None:
        print(f"ERROR: cannot listen on {host}:{port}: "
              f"{error.strerror or error}", file=sys.stderr)
        return 1
    srv.local_only = host in _LOCAL_NAMES
    shown = "127.0.0.1" if host == "0.0.0.0" else host
    url = f"http://{shown}:{srv.server_port}/"
    print(f"Blend -> Code {__version__} is running: {url}", flush=True)
    if not srv.local_only:
        print("Everyone who can reach this computer can use it (--host).")
    print("Upload a .blend in the browser, copy the code, paste it into a chat.")
    print("(Press Ctrl+C to stop)", flush=True)
    if open_browser:
        timer = threading.Timer(1.0, _webbrowser.open, (url,))
        timer.daemon = True
        timer.start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        srv.server_close()
    return 0


def _standalone_main(argv):
    parser = _arguments()
    args = parser.parse_args(argv[1:])
    if args.install_zstandard:
        _install_zstandard()
    if args.benchmark is not None:
        if args.benchmark.lower().endswith((".blend", ".blend1")):
            parser.error("--benchmark takes the name of a report file and "
                         "would overwrite this .blend file")
        text, _data = _run_benchmark()
        if args.benchmark:
            with open(args.benchmark, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"Benchmark report written to {args.benchmark}")
        else:
            print(text.rstrip())
        return 0
    if args.target and not args.target.isdecimal():
        return _main(args)
    if args.info or args.out:
        parser.error("no .blend file given")
    port = int(args.target) if args.target else _env_int("PORT", 8000)
    if not 0 < port < 65536:
        parser.error(f"invalid port: {port}")
    return _single_serve(args.host, port, not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(_standalone_main(sys.argv))
