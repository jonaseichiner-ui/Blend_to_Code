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

__version__ = "1.7.0"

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
    """Rueckwaerts-Bitreader (wie FSE/Huffman-Streams in zstd)."""
    __slots__ = ("d", "pos")

    def __init__(self, data):
        if not data or data[-1] == 0:
            raise _PzError("invalid bit stream (no end mark)")
        hb = data[-1].bit_length() - 1  # highest set bit = end mark
        self.d = data
        self.pos = (len(data) - 1) * 8 + hb  # next bit to read: pos-1

    def read(self, n):
        # Backwards: the first bit read is the MSB of the value (values are
        # written forwards LSB first, reading backwards reverses them)
        p = self.pos
        v = 0
        d = self.d
        for _ in range(n):
            p -= 1
            bit = ((d[p >> 3] >> (p & 7)) & 1) if p >= 0 else 0
            v = (v << 1) | bit
        self.pos = p
        return v

    def peek_huff(self, n):
        # Peek n bits; the first bit read = MSB (Huffman prefix codes)
        p = self.pos
        v = 0
        d = self.d
        for _ in range(n):
            p -= 1
            bit = ((d[p >> 3] >> (p & 7)) & 1) if p >= 0 else 0
            v = (v << 1) | bit
        return v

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
    """Lookup-Tabelle: Praefix -> (Symbol, Bitlaenge)."""
    order = sorted((w, sym) for sym, w in enumerate(weights) if w > 0)
    table = [None] * (1 << max_bits)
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
        entry = (sym, length)
        for k in range(base, base + (1 << (max_bits - length))):
            table[k] = entry
    return table


def _pz_huff_decode_stream(data, table, max_bits, n_symbols):
    rev = _PzRevBits(data)
    out = bytearray()
    for _ in range(n_symbols):
        entry = table[rev.peek_huff(max_bits)]
        if entry is None:
            raise _PzError("invalid Huffman code")
        sym, length = entry
        rev.read(length)
        out.append(sym)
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
    28: "POINTCLOUD", 29: "VOLUME",
}
DATA_CLASS_TO_BPY = {
    "Mesh": "MESH", "Curve": "CURVE", "bArmature": "ARMATURE",
    "Armature": "ARMATURE", "Lattice": "LATTICE", "MetaBall": "META",
    "PointCloud": "POINTCLOUD", "Volume": "VOLUME", "Speaker": "SPEAKER",
    "Lamp": "LIGHT", "Camera": "CAMERA", "bGPdata": "GPENCIL",
    "GreasePencil": "GPENCIL",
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
    'CorrectiveSmoothModifierData': 'MOD/CORRECTIVE_SMOOTH',
    'CurveModifierData': 'MOD/CURVE',
    'DataTransferModifierData': 'MOD/DATA_TRANSFER',
    'DecimateModifierData': 'MOD/DECIMATE',
    'DisplaceModifierData': 'MOD/DISPLACE',
    'EdgeSplitModifierData': 'MOD/EDGE_SPLIT',
    'ExplodeModifierData': 'MOD/EXPLODE',
    'HookModifierData': 'MOD/HOOK',
    'LaplacianDeformModifierData': 'MOD/LAPLACIANDEFORM',
    'LaplacianSmoothModifierData': 'MOD/LAPLACIANSMOOTH',
    'LatticeModifierData': 'MOD/LATTICE',
    'MaskModifierData': 'MOD/MASK',
    'MeshCacheModifierData': 'MOD/MESH_CACHE',
    'MeshDeformModifierData': 'MOD/MESH_DEFORM',
    'MeshSeqCacheModifierData': 'MOD/MESH_SEQUENCE_CACHE',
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
FunctionNodeAlignEulerToVector FunctionNodeAlignRotationToVector
FunctionNodeAxesToRotation FunctionNodeAxisAngleToRotation FunctionNodeBitMath
FunctionNodeBooleanMath FunctionNodeCombineColor FunctionNodeCombineMatrix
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
FIELD_MAPS = {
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
        ('protect', 'protect', 'v', None, 0.0),
        ('use_edge_cut', 'flag', 'b', (4, False), False),
        ('show_unborn', 'flag', 'b', (8, False), True),
        ('show_alive', 'flag', 'b', (16, False), True),
        ('show_dead', 'flag', 'b', (32, False), True),
        ('use_size', 'flag', 'b', (2, False), False),
        ('particle_uv', 'uvname', 's', None, ''),
        ('invert_vertex_group', 'flag', 'b', (64, False), False),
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
    'NODE/FunctionNodeMatchString': (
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
    'NODE/GeometryNodeDistributePointsInVolume': (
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
    'NODE/GeometryNodeFillCurve': (
        ('mode', 'storage.mode', 'e', (0, {0: 'TRIANGLES', 1: 'NGONS'}), 'TRIANGLES'),
    ),
    'NODE/GeometryNodeFilletCurve': (
        ('mode', 'storage.mode', 'e', (0, {0: 'BEZIER', 1: 'POLY'}), 'BEZIER'),
    ),
    'NODE/GeometryNodeForeachGeometryElementOutput': (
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
    'NODE/GeometryNodeMergeByDistance': (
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
    'NODE/GeometryNodeMeshToVolume': (
        ('resolution_mode', 'storage.resolution_mode', 'e', (0, {0: 'VOXEL_AMOUNT', 1: 'VOXEL_SIZE'}), 'VOXEL_AMOUNT'),
    ),
    'NODE/GeometryNodeObjectInfo': (
        ('transform_space', 'storage.transform_space', 'e', (0, {0: 'ORIGINAL', 1: 'RELATIVE'}), 'ORIGINAL'),
    ),
    'NODE/GeometryNodePointsToVolume': (
        ('resolution_mode', 'storage.resolution_mode', 'e', (0, {0: 'VOXEL_AMOUNT', 1: 'VOXEL_SIZE'}), 'VOXEL_AMOUNT'),
    ),
    'NODE/GeometryNodeProximity': (
        ('target_element', 'storage.target_element', 'e', (0, {0: 'POINTS', 1: 'EDGES', 2: 'FACES'}), 'FACES'),
    ),
    'NODE/GeometryNodeRaycast': (
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
        ('mapping', 'storage.mapping', 'e', (0, {0: 'INTERPOLATED', 1: 'NEAREST'}), 'INTERPOLATED'),
    ),
    'NODE/GeometryNodeRemoveAttribute': (
        ('pattern_mode', 'custom1', 'e', (0, {0: 'EXACT', 1: 'WILDCARD'}), 'EXACT'),
    ),
    'NODE/GeometryNodeRepeatOutput': (
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('inspection_index', 'storage.inspection_index', 'v', None, 0),
    ),
    'NODE/GeometryNodeResampleCurve': (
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
    'NODE/GeometryNodeSetCurveNormal': (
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
    'NODE/GeometryNodeSubdivisionSurface': (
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
    'NODE/GeometryNodeTransform': (
        ('mode', 'custom1', 'e', (0, {0: 'COMPONENTS', 1: 'MATRIX'}), 'COMPONENTS'),
    ),
    'NODE/GeometryNodeTriangulate': (
        ('quad_method', 'custom1', 'e', (0, {0: 'BEAUTY', 1: 'FIXED', 2: 'FIXED_ALTERNATE', 3: 'SHORTEST_DIAGONAL', 4: 'LONGEST_DIAGONAL'}), 'SHORTEST_DIAGONAL'),
        ('ngon_method', 'custom2', 'e', (0, {0: 'BEAUTY', 1: 'CLIP'}), 'BEAUTY'),
    ),
    'NODE/GeometryNodeTrimCurve': (
        ('mode', 'storage.mode', 'e', (0, {0: 'FACTOR', 1: 'LENGTH'}), 'FACTOR'),
    ),
    'NODE/GeometryNodeUVUnwrap': (
        ('method', 'storage.method', 'e', (0, {0: 'ANGLE_BASED', 1: 'CONFORMAL'}), 'ANGLE_BASED'),
    ),
    'NODE/GeometryNodeViewer': (
        ('ui_shortcut', 'custom1', 'v', None, 0),
        ('active_index', 'storage.active_index', 'v', None, 0),
        ('domain', 'storage.domain', 'e', (0, {-1: 'AUTO', 0: 'POINT', 1: 'EDGE', 2: 'FACE', 3: 'CORNER', 4: 'CURVE', 5: 'INSTANCE', 6: 'LAYER'}), 'AUTO'),
        ('data_type', 'storage.data_type', 'e', (0, {10: 'FLOAT', 11: 'INT', 20: 'FLOAT4X4', 47: 'FLOAT_COLOR', 48: 'FLOAT_VECTOR', 50: 'BOOLEAN', 52: 'QUATERNION'}), 'FLOAT'),
    ),
    'NODE/GeometryNodeVolumeToMesh': (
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
    'NODE/ShaderNodeOutputLight': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputLineStyle': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('blend_type', 'custom1', 'e', (31, {0: 'MIX', 1: 'ADD', 2: 'MULTIPLY', 3: 'SUBTRACT', 4: 'SCREEN', 5: 'DIVIDE', 6: 'DIFFERENCE', 7: 'DARKEN', 8: 'LIGHTEN', 9: 'OVERLAY', 10: 'DODGE', 11: 'BURN', 12: 'HUE', 13: 'SATURATION', 14: 'VALUE', 15: 'COLOR', 16: 'SOFT_LIGHT', 17: 'LINEAR_LIGHT', 18: 'EXCLUSION'}), 'MIX'),
        ('use_alpha', 'custom2', 'b', (1, False), False),
        ('use_clamp', 'custom2', 'b', (2, False), False),
    ),
    'NODE/ShaderNodeOutputMaterial': (
        ('is_active_output', 'flag', 'b', (64, False), None),
        ('target', 'custom1', 'e', (0, {0: 'ALL', 1: 'EEVEE', 2: 'CYCLES'}), 'ALL'),
    ),
    'NODE/ShaderNodeOutputWorld': (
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
    'SCENE': (
        ('frame_step', 'r.frame_step', 'v', None, 1),
        ('gravity', 'physics_settings.gravity', 'v', None, (0.0, 0.0, -9.81)),
        ('use_gravity', 'physics_settings.flag', 'b', (1, False), True),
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
        ('render.image_settings.media_type', 'r.im_format.imtype', 'e', (13, {1: 'IMAGE', 8: 'VIDEO', 12: 'MULTI_LAYER_IMAGE'}), 'IMAGE'),
        ('render.image_settings.file_format', 'r.im_format.imtype', 'e', (63, {0: 'TARGA', 1: 'IRIS', 4: 'JPEG', 14: 'TARGA_RAW', 17: 'PNG', 20: 'BMP', 21: 'HDR', 22: 'TIFF', 23: 'OPEN_EXR', 24: 'FFMPEG', 26: 'CINEON', 27: 'DPX', 28: 'OPEN_EXR_MULTILAYER', 30: 'JPEG2000', 35: 'WEBP'}), 'PNG'),
        ('render.image_settings.color_mode', 'r.im_format.planes', 'e', (0, {8: 'BW', 24: 'RGB', 32: 'RGBA'}), 'RGBA'),
        ('render.image_settings.color_depth', 'r.im_format.depth', 'e', (0, {2: '8', 16: '16'}), '8'),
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


def read_mapped(key, struct_obj):
    """[(python_attribute, value)] of all settings that differ from
    Blender's defaults, for one parsed struct. A tuple of strings for an
    enum means: try these identifiers in order (renamed between versions).
    Set-type enums come back as frozenset."""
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
        for v in value if isinstance(value, list) else [value]:
            try:
                setattr(target, attr, v)
                break
            except Exception as e:
                error = e
        else:
            print(f'Not set: {owner!r}.{path} = {value!r} ({error})')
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
def _node(tree, idname, name, location, props):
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
    "_link": '''
def _link(tree, node_a, output, node_b, input):
    if node_a and node_b:
        a, b = _sock(node_a.outputs, output), _sock(node_b.inputs, input)
        if a and b:
            tree.links.new(a, b)
        else:
            print(f'Not linked: {node_a.name}[{output!r}] -> {node_b.name}[{input!r}]')
''',
    "_interface": '''
def _interface(tree, name, in_out, socket_type, default=None):
    """Add an input or output to a node group."""
    try:
        if hasattr(tree, 'interface'):
            s = tree.interface.new_socket(name=name, in_out=in_out, socket_type=socket_type)
        else:  # before Blender 4.0
            s = (tree.inputs if in_out == 'INPUT' else tree.outputs).new(socket_type, name)
        if default is not None:
            s.default_value = default
    except Exception as e:
        print(f'Not created: {tree.name} {in_out} {name!r} {socket_type} ({e})')
''',
    "_ramp": '''
def _ramp(node, stops, color_mode, interpolation, hue_interpolation):
    ramp = getattr(node, 'color_ramp', None)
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
def _curves(node, curves):
    mapping = getattr(node, 'mapping', None)
    if mapping is None:
        return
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
    if like and hasattr(data, 'action_slot'):
        try:
            data.action_slot = like.animation_data.action_slot
        except Exception as e:
            print(f'Not set: action slot of {owner.name} ({e})')
''',
    "_keys": '''
def _keys(owner, action, path, index, keys, linear_extend=False, cycles=None):
    """Create one F-Curve. keys: (frame, value, interpolation, easing,
    left handle, right handle, left type, right type)"""
    if hasattr(action, 'fcurve_ensure_for_datablock'):  # Blender 4.4+
        curve = action.fcurve_ensure_for_datablock(owner, path, index=index)
    else:
        curve = action.fcurves.find(path, index=index) or action.fcurves.new(path, index=index)
    curve.keyframe_points.add(len(keys))
    for p, (frame, value, interpolation, easing, left, right, lt, rt) in zip(
            curve.keyframe_points, keys):
        p.co = frame, value
        p.interpolation, p.easing = interpolation, easing
        p.handle_left_type, p.handle_right_type = lt, rt
        if left:
            p.handle_left, p.handle_right = left, right
    if linear_extend:
        curve.extrapolation = 'LINEAR'
    if cycles:
        m = curve.modifiers.new('CYCLES')
        m.mode_before, m.mode_after, m.cycles_before, m.cycles_after = cycles
    curve.update()
''',
    "_driver": '''
def _driver(owner, path, index, kind, expression, use_self, variables):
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
''',
}
# What each helper needs besides itself
SCRIPT_HELPER_NEEDS = {
    "_node": ("_new", "_set"), "_image": ("_set",), "_inputs": ("_sock",), "_link": ("_sock",),
    "_driver": ("_set",),
}

# Node groups get new socket identifiers, so their sockets go by position.
SOCKETS_BY_POSITION = {"ShaderNodeGroup", "GeometryNodeGroup",
                       "NodeGroupInput", "NodeGroupOutput"}
# Nodes whose sockets are defined by an item list that is not exported.
DYNAMIC_NODES = {
    "GeometryNodeSimulationInput", "GeometryNodeSimulationOutput",
    "GeometryNodeRepeatInput", "GeometryNodeRepeatOutput",
    "GeometryNodeForeachGeometryElementInput",
    "GeometryNodeForeachGeometryElementOutput", "GeometryNodeBake",
    "GeometryNodeCaptureAttribute", "GeometryNodeMenuSwitch",
    "GeometryNodeIndexSwitch", "GeometryNodeViewer",
}
# DNA struct -> bpy.data collection, for references between data-blocks
DATA_COLLECTIONS = {
    "Object": "objects", "Collection": "collections", "Image": "images",
    "Material": "materials", "NodeTree": "node_groups",
    "bNodeTree": "node_groups", "Text": "texts", "bAction": "actions",
    "Mesh": "meshes", "Curve": "curves", "Lamp": "lights",
    "Camera": "cameras", "bArmature": "armatures", "World": "worlds",
    "Scene": "scenes", "Lattice": "lattices", "Speaker": "speakers",
    "MetaBall": "metaballs",
}
# Properties that decide which values others accept are set first.
SET_FIRST = {k: i for i, k in enumerate((
    "dimensions", "data_type", "display_settings.display_device",
    "view_settings.view_transform", "render.image_settings.media_type",
    "render.image_settings.file_format"))}

# Value and RGB nodes keep their setting in the output socket.
VALUE_IN_OUTPUT_NODES = {"ShaderNodeValue", "ShaderNodeRGB", "ShaderNodeNormal"}
KNOWN_NODE_TYPES |= {"NodeFrame", "NodeReroute", "NodeGroupInput",
                     "NodeGroupOutput", "ShaderNodeGroup", "GeometryNodeGroup"}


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
    if isinstance(v, tuple):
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


def _m4_from_flat16(seq):
    try:
        s = [float(x) for x in (seq or ())]
    except Exception:
        return _m4_identity()
    if len(s) != 16:
        return _m4_identity()
    return tuple(tuple(s[r * 4:r * 4 + 4]) for r in range(4))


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


def _euler_mat(rx, ry, rz, order):
    angs = {'X': rx, 'Y': ry, 'Z': rz}
    idx = {'X': 0, 'Y': 1, 'Z': 2}
    M = _m4_identity()
    for ax in reversed(order):
        M = _m4_mul(_rot_axis_mat(idx[ax], angs[ax]), M)
    return M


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


_EULER_ORDERS = {2: 'XYZ', 3: 'XZY', 4: 'YXZ', 5: 'YZX', 6: 'ZXY', 7: 'ZYX'}


def _obj_local_matrix(info):
    loc = _v3(info.get("loc"), (0, 0, 0))
    dloc = _v3(info.get("dloc"), (0, 0, 0))
    rot = _v3(info.get("rot"), (0, 0, 0))
    drot = _v3(info.get("drot"), (0, 0, 0))
    scale = _v3(info.get("scale"), (1, 1, 1))
    dsize = _v3(info.get("dsize"), (1, 1, 1))
    mode = info.get("rotmode")
    if mode == 0:
        qq = info.get("quat") or (1, 0, 0, 0)
        R = _quat_mat((float(qq[0]), float(qq[1]), float(qq[2]), float(qq[3])))
        if any(drot):
            R = _m4_mul(_euler_mat(drot[0], drot[1], drot[2], 'XYZ'), R)
    elif mode == 1:
        R = _axisangle_mat(info.get("rot_axis") or (0, 0, 1), info.get("rot_angle") or 0.0)
        if any(drot):
            R = _m4_mul(_euler_mat(drot[0], drot[1], drot[2], 'XYZ'), R)
    else:
        order = _EULER_ORDERS.get(mode, 'XYZ')
        R = _euler_mat(rot[0] + drot[0], rot[1] + drot[1], rot[2] + drot[2], order)
    sx = scale[0] * dsize[0]; sy = scale[1] * dsize[1]; sz = scale[2] * dsize[2]
    S = ((sx, 0, 0, 0), (0, sy, 0, 0), (0, 0, sz, 0), (0, 0, 0, 1))
    T = ((1, 0, 0, loc[0] + dloc[0]), (0, 1, 0, loc[1] + dloc[1]),
         (0, 0, 1, loc[2] + dloc[2]), (0, 0, 0, 1))
    return _m4_mul(T, _m4_mul(R, S))


_PREVIEW_PALETTE = [[198, 110, 78], [96, 150, 196], [120, 178, 120], [206, 170, 90], [160, 130, 196], [90, 180, 190], [196, 120, 150], [150, 160, 110]]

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
    """Vertex budget per mesh, proportional to its size. Small meshes keep
    a minimum, so that they do not end up empty. sizes: [(name, vertices)]"""
    total = sum(n for _name, n in sizes)
    if total <= cap:
        return dict(sizes)
    count = sum(1 for _name, n in sizes if n > 0) or 1
    minimum = max(1, min(24, cap // count // 2))
    shares = {name: min(n, max(int(cap * n / total), min(n, minimum)))
              for name, n in sizes if n > 0}
    used = sum(shares.values())
    if used > cap:
        shares = {k: max(1, int(v * cap / used)) for k, v in shares.items()}
    return shares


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
        self.version_str = "unknown"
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

        walk(root, result)
        if len(result) == 1:
            _only = next(iter(result))
            if _only in ("user_properties", "") and isinstance(result[_only], dict):
                return result[_only]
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
        vals = struct.unpack(self.reader.endian + "f" * need, raw[: need * 4])
        return [tuple(vals[i:i + 2]) for i in range(0, len(vals), 2)]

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
        dom_map = {"vdata": 0, "edata": 1, "pdata": 2, "ldata": 3, "fdata": 2}
        want = dom_map.get(domain)
        is_mesh = safe_get(obj, "totvert") is not None
        counts = {0: int_val(safe_get(obj, "totvert"))
                     or int_val(safe_get(obj, "totpoint")),
                  1: int_val(safe_get(obj, "totedge")),
                  2: int_val(safe_get(obj, "totpoly")),
                  3: int_val(safe_get(obj, "totloop"))}
        out = []
        for e in entries:
            adom = e[2]
            if is_mesh and want is not None and adom != want:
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
            # Altdateien (< 2.80): Gruppennamen in Object.defbase
            _mn = obj_name(mesh)
            for _ob in self.list_struct("Object"):
                if obj_name(safe_get(_ob, "data")) == _mn:
                    for vg in listbase_items(safe_get(_ob, "defbase")):
                        names.append(cstr(safe_get(vg, "name")))
                    break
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
        """Farb-Attribute: Typ 47 = FLOAT_COLOR (float4), Typ 17 = BYTE_COLOR."""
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
            "key_action": None, "key_drivers": [],
            "idprops": self.extract_idprops(safe_get(mesh, "id")),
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
            "fields": read_mapped("CURVE/" + ctype, curve),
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
        self.curves[name] = info
        return info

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
                if stype == 5 and len(raw) >= 8:  # Int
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
        if action is None and not drivers:
            return None
        return {"action": obj_name(action),
                "slot": int_val(safe_get(adt, "slot_handle")),
                "drivers": drivers}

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
            ninfo["fields"] = read_mapped("NODE/" + ninfo["idname"], node)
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
            elif safe_get(storage, "mapping") is not None:
                ninfo["curves"] = self._extract_curve_mapping(
                    safe_get(storage, "mapping"))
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
        _iface = []
        try:
            _ti = safe_get(tree, "tree_interface")
            if _ti is not None:
                def _walk_panel(_panel, _depth=0):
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
                            })
                        else:
                            _walk_panel(_it, _depth + 1)
                _walk_panel(safe_get(_ti, "root_panel"))
        except Exception as e:
            self.warn("The inputs and outputs of a node group could not be "
                      f"read: {e}")
        result["interface"] = _iface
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
                })
                _collect_bones(safe_get(bone, "childbase"))

        _collect_bones(safe_get(arm, "bonebase"))
        info = {"name": name, "bones": bones,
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
            _pf_ptr = ptr_of(img, "packedfile")
            if not _pf_ptr:
                _items = listbase_items(safe_get(img, "packedfiles"), 1)
                _pf_ptr = ptr_of(_items[0], "packedfile") if _items else 0
            _pf = self.reader.obj_from_addr(_pf_ptr) if _pf_ptr else None
            if _pf is not None:
                _size = int_val(safe_get(_pf, "size"))
                _dptr = ptr_of(_pf, "data")
                if _size > 0 and _dptr:
                    _b, _data = self.reader.block_bytes(_dptr)
                    if _data and len(_data) >= _size:
                        info["packed"] = bytes(_data[:_size])
                        if info["packed"][:8] == b"\x89PNG\r\n\x1a\n" and \
                                len(info["packed"]) >= 24:
                            info["size"] = struct.unpack(
                                ">II", info["packed"][16:24])
        except Exception as e:
            self.warn(f"Image '{name}': the packed file could not be read: {e}")
        self.images[name] = info
        return info

    def extract_simple_data(self, data_obj, category):
        """Lattice, MetaBall, PointCloud, Volume, Speaker, GPencil u.ae."""
        name = obj_name(data_obj) or category
        key = (category, name)
        if key in self.simple_data:
            return self.simple_data[key]
        info = {"category": category, "name": name,
                "props": simple_props(data_obj, skip=("id", "adt"))}
        if category == "SPEAKER":
            info["fields"] = read_mapped("SPEAKER", data_obj)
        if category == "LATTICE":
            info["points_u"] = int_val(safe_get(data_obj, "pntsu"))
            info["points_v"] = int_val(safe_get(data_obj, "pntsv"))
            info["points_w"] = int_val(safe_get(data_obj, "pntsw"))
        elif category == "META":
            elems = []
            el_list = listbase_items(safe_get(data_obj, "elems"))
            if not el_list:
                el_list = listbase_items(safe_get(data_obj, "elements"))
            for el in el_list:
                co = safe_get(el, "co")
                if co is None:
                    co = (safe_get(el, "x") or 0.0, safe_get(el, "y") or 0.0,
                          safe_get(el, "z") or 0.0)
                elems.append({
                    "co": tuple(co),
                    "radius": safe_get(el, "rad") if safe_get(el, "rad") is not None
                              else safe_get(el, "radius"),
                    "stiffness": safe_get(el, "s") if safe_get(el, "s") is not None
                                 else safe_get(el, "stiffness"),
                    "type": int_val(safe_get(el, "type")),
                })
            info["elements"] = elems
        elif category == "POINTCLOUD":
            info["totpoint"] = int_val(safe_get(data_obj, "totpoint"))
            # Positions from the layer 'position' (PointCloud: pdata, like a
            # mesh: vdata)
            try:
                _lays = []
                for _dom in ("pdata", "vdata"):
                    _lays = self._cd_layers(data_obj, _dom)
                    if _lays:
                        break
                for lay in _lays:
                    if cstr(safe_get(lay, "name")) == "position":
                        pos = self._decode_float_layer(
                            self._layer_data_ptr(lay), info["totpoint"])
                        if pos:
                            info["positions"] = pos[:5000]
                        if pos and len(pos) > 5000:
                            self.warn(f"Point cloud '{name}': only the first "
                                      f"5000 of {len(pos)} points are written.")
            except Exception as e:
                self.warn(f"Point cloud '{name}' could not be read: {e}")
        self.simple_data[key] = info
        return info

    # -- Animation / drivers --------------------------------------------------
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
        cycles, others = None, 0
        for mod in listbase_items(safe_get(fc, "modifiers")):
            if int_val(safe_get(mod, "type")) == 4:
                d = safe_get(mod, "data")
                cycles = tuple(
                    ("NONE", "REPEAT", "REPEAT_OFFSET", "MIRROR")[
                        int_val(safe_get(d, f)) & 3]
                    for f in ("before_mode", "after_mode")) + (
                    int_val(safe_get(d, "before_cycles")),
                    int_val(safe_get(d, "after_cycles")))
            else:
                others += 1
        return {
            "rna_path": cstr(_rp) if _rp else "",
            "array_index": int_val(safe_get(fc, "array_index")),
            "linear_extend": int_val(safe_get(fc, "extend")) == 1,
            "cycles": cycles, "other_modifiers": others,
            "keys": keys,
        }

    def extract_action(self, act):
        name = obj_name(act) or "Action"
        if name in self.actions:
            return self.actions[name]
        fcurves = []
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
            "frame_start": safe_get(act, "frame_start"),
            "frame_end": safe_get(act, "frame_end"),
        }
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
            drivers.append({
                "rna_path": self.extract_fcurve(fc)["rna_path"],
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
            _settings = {}
            try:
                if cls == "ClothModifierData":
                    _sim = safe_get(cur, "sim_parms")
                    if _sim is not None:
                        _settings = simple_props(_sim) or {}
                elif cls in ("SoftBodyModifierData", "SoftbodyModifierData"):
                    _sb = safe_get(obj, "soft")
                    if _sb is None:
                        for _cand in ("settings", "sett", "soft"):
                            _sb = safe_get(cur, _cand)
                            if _sb is not None:
                                break
                    if _sb is not None:
                        _settings = simple_props(_sb) or {}
                elif cls == "ParticleSystemModifierData":
                    _psys = safe_get(cur, "psys")
                    if _psys is not None:
                        _part = safe_get(_psys, "part")
                        _settings = simple_props(_part) if _part is not None else {}
                        _settings["_psys_name"] = cstr(safe_get(_psys, "name"))
            except Exception:
                _settings = {}
            inputs = {}
            if cls == "NodesModifierData":
                inputs = self.extract_idprops(safe_get(cur, "settings"))
                if len(inputs) == 1 and isinstance(
                        next(iter(inputs.values())), dict):
                    inputs = next(iter(inputs.values()))
            mods.append({
                "name": mname, "class": cls,
                "bpy_type": modifier_bpy_type(cls),
                "type_int": int_val(safe_get(base, "type")),
                "props": props, "refs": refs, "settings": _settings,
                "fields": (read_mapped("MOD/" + modifier_bpy_type(cls), cur)
                           + read_mapped("MODBASE", cur)),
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
                else:
                    self.extract_simple_data(data_obj, data_cls or "DATA")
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
                    }
                    _prop = safe_get(_pc, "prop")
                    if _prop is not None:
                        _fake_id = type("_FakeID", (), {"properties": _prop})()
                        _entry["props"] = self.extract_idprops(_fake_id) or {}
                    else:
                        _entry["props"] = {}
                    _cs = safe_get(_pc, "custom")
                    if _cs is not None:
                        _entry["custom_shape"] = obj_name(_cs)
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
                    for k, v in read_mapped("SCENE", sc)],
                "root": self._scene_root(sc),
                "anim": self._extract_anim(sc),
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
                "nodetree": self.extract_nodetree(safe_get(w, "nodetree"))
                if self.options.get("include_nodes", True)
                else {"nodes": [], "links": []}}

    # -- Reading everything ---------------------------------------------------
    # Data-blocks that are not converted: struct name in the file -> text
    NOT_CONVERTED = {
        "bSound": "sound", "MovieClip": "movie clip", "Mask": "mask",
        "Tex": "texture (brushes, particles, Displace)",
        "LightProbe": "light probe", "Curves": "hair curves",
        "CacheFile": "cache file (Alembic, USD)"}

    def _warn_not_converted(self):
        for struct_name, what in self.NOT_CONVERTED.items():
            names = [obj_name(b) for b in self.list_struct(struct_name)]
            if names:
                self.warn(f"Not converted: {what}: " + _some(names))
        fonts = [obj_name(f) for f in self.list_struct("VFont")
                 if cstr(_stored_value(f, "filepath|name") or b"")
                 != "<builtin>"]
        if fonts:
            self.warn("Not converted: font: " + _some(fonts)
                      + "; the texts get Blender's default font")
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
            if ptr_of(scene, "compositing_node_group") or \
                    ptr_of(scene, "nodetree"):
                self.warn(f"Scene '{obj_name(scene)}': the compositor nodes "
                          "are not converted")
        loose = [i["name"] for i in self.images.values()
                 if i["filepath"] and not i.get("packed")
                 and i["type"] not in (4, 5)]
        if loose:
            self.warn("Not packed, the script loads it from its file: image: "
                      + _some(loose))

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
            for lamp in self.list_struct("Lamp"):
                self.extract_lamp(lamp)
            for cam in self.list_struct("Camera"):
                self.extract_camera(cam)
            for arm_name in ("bArmature", "Armature"):
                for arm in self.list_struct(arm_name):
                    self.extract_armature(arm)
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

    def _emit_block(self, ap, var, info):
        """What all data-blocks have in common."""
        if info.get("fake_user"):
            ap(f"{var}.use_fake_user = True")
        self._animated.append((var, info.get("anim")))

    def _emit_idprops(self, ap, var, props):
        for k, v in (props or {}).items():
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
        if node["idname"] in SOCKETS_BY_POSITION:
            return index
        sock = node[sockets][index]
        key = sock.get("renamed") or sock["identifier"] or sock["name"]
        if node["idname"] == "ShaderNodeBsdfPrincipled" and \
                sockets == "inputs" and key in PRINCIPLED_RENAMED:
            key += "|" + PRINCIPLED_RENAMED[key]
        return key

    def _gen_node_tree(self, L, tree, ntv, prefix, owner_var=None):
        ap = L.append
        if owner_var:
            ap(f"{owner_var}.use_nodes = True")
            ap(f"{ntv} = {owner_var}.node_tree")
            ap(f"{ntv}.nodes.clear()")
        self._animated.append((ntv, tree.get("anim")))
        nodes = {}
        for ni, node in enumerate(tree.get("nodes", [])):
            if node.get("skip"):
                continue
            nv = f"node_{prefix}_{ni}"
            nodes[node["name"]] = (nv, node)
            idname = node["idname"] or "ShaderNodeBsdfPrincipled"
            what = f"Node '{node['name']}'"
            if idname in DYNAMIC_NODES:
                self.warn(f"{what} ({idname}): its own item list is not "
                          "exported; check this node and its links.")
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
                b = node["ramp"]
                stops = ", ".join(f"({fnum(p)}, {vec_repr(c)})"
                                  for p, c in b["stops"])
                ap(f"_ramp({nv}, [{stops}], {b['color_mode']!r}, "
                   f"{b['interpolation']!r}, {b['hue_interpolation']!r})")
            if node.get("curves"):
                curves = ", ".join(
                    "[" + ", ".join(f"({fnum(x)}, {fnum(y)}, {h!r})"
                                    for x, y, h in c) + "]"
                    for c in node["curves"])
                ap(f"_curves({nv}, [{curves}])")
            for sockets, tail in (("inputs", ")"), ("outputs", ", 'outputs')")):
                vals = [(self._socket_key(node, sockets, i), s["default"])
                        for i, s in enumerate(node.get(sockets, []))
                        if s["default"] is not None]
                now, later = self._split_refs(vals, what)
                if now:
                    for line in self._call_lines(f"_inputs({nv}, ", now, tail):
                        ap(line)
                if later:
                    self._late += self._call_lines(f"_inputs({nv}, ", later, tail)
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
            for sock in tree.get("interface", []):
                stype = sock.get("socket_type") or "NodeSocketGeometry"
                for in_out, bit in (("INPUT", 1), ("OUTPUT", 2)):
                    if not sock.get("flag", 1) & bit:
                        continue
                    default = sock.get("default") if bit == 1 else None
                    tail = "" if default is None else ", " + self._value_code(default)
                    ap(f"_interface(group_{gi}, {sock['name']!r}, {in_out!r}, "
                       f"{stype!r}{tail})")
        ap("")

    def _gen_node_groups_fill(self, L):
        for gi, tree in enumerate(self.node_groups.values()):
            self._gen_node_tree(L, tree, f"group_{gi}", f"g{gi}")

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
        try:
            return self._detect_primitive_inner(verts, info.get("polys") or [])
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
                if self.options.get("include_uvs", True):
                    _uvnames = [n for n, _d in info.get("uv_layers", [])]
                    ap(f"for _l in list({mv}.uv_layers):")
                    ap(f"    if _l.name in {_uvnames!r}: {mv}.uv_layers.remove(_l)")
                else:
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
                                          else []):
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

            # Material slots
            for slot_name in info.get("materials", []):
                if slot_name:
                    ap(f"{mv}.materials.append(bpy.data.materials[{slot_name!r}])")
                else:
                    ap(f"{mv}.materials.append(None)")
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
            self._emit_set(ap, cv, info["fields"], f"Curve '{name}'")
            self._emit_block(ap, cv, info)
            for slot_name in info.get("materials", []):
                if slot_name:
                    ap(f"{cv}.materials.append(bpy.data.materials[{slot_name!r}])")
            # Splines
            if bpy_type == "SURFACE" and any(
                    sp["pntsv"] > 1 for sp in info["splines"]):
                self.warn(f"Surface '{name}': bpy cannot create a grid of "
                          "surface points, only one row of points per patch "
                          "is rebuilt.")
            for sp in info.get("splines", []) if bpy_type != "FONT" else []:
                stype = SPLINE_TYPE_MAP.get(sp["type_int"], "POLY")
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
            if cat == "LATTICE":
                ap(f"{var} = bpy.data.lattices.new(name={name!r})")
                if info.get("points_u"):
                    ap(f"{var}.points_u = {info['points_u']}")
                    ap(f"{var}.points_v = {info['points_v']}")
                    ap(f"{var}.points_w = {info['points_w']}")
            elif cat == "META":
                ap(f"{var} = bpy.data.metaballs.new(name={name!r})")
                elems = info.get("elements", [])
                for el in elems:
                    ap(f"_el = {var}.elements.new()")
                    ap(f"_el.co = {vec_repr(el['co'], 3)}")
                    if el.get("radius"):
                        ap(f"_el.radius = {fnum(el['radius'])}")
                    if el.get("stiffness") is not None:
                        ap(f"_el.stiffness = {fnum(el['stiffness'])}")
            elif cat == "POINTCLOUD":
                pos = info.get("positions")
                if pos:
                    pos_repr = py_repr(pos) if isinstance(pos, (list, tuple)) else repr(pos)
                    ap(f"# Point cloud '{name}': {info.get('totpoint')} points, "
                       "made from a temporary mesh")
                    ap(f"{var} = bpy.data.objects.new({name!r} + '_tmp', "
                       f"bpy.data.meshes.new({name!r} + '_tmpmesh'))")
                    ap(f"bpy.context.collection.objects.link({var})")
                    ap(f"{var}.data.from_pydata({pos_repr}, [], [])")
                    ap(f"{var}.data.update()")
                    ap("bpy.ops.object.select_all(action='DESELECT')")
                    ap(f"{var}.select_set(True)")
                    ap(f"bpy.context.view_layer.objects.active = {var}")
                    ap("bpy.ops.object.convert(target='POINTCLOUD')")
                    # convert replaces the object with a point cloud object:
                    # keep the data-block and remove the temporary object (the
                    # object section makes the real one).
                    ap("_pc_obj = bpy.context.view_layer.objects.active")
                    ap(f"{var} = _pc_obj.data")
                    ap(f"{var}.name = {name!r}")
                    ap("bpy.data.objects.remove(_pc_obj)")
                else:
                    ap(f"{var} = bpy.data.pointclouds.new(name={name!r})")
                    ap(f"# Point cloud '{name}': {info.get('totpoint', 0)} points, "
                       "positions could not be read")
            elif cat == "VOLUME":
                ap(f"{var} = bpy.data.volumes.new(name={name!r})")
                ap(f"# Raw values of the volume: {_dict_comment(info.get('props', {}))}")
            elif cat == "SPEAKER":
                ap(f"{var} = bpy.data.speakers.new(name={name!r})")
                self._emit_set(ap, var, info["fields"], f"Speaker '{name}'")
            else:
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
            ap(f"armdata_{ai} = bpy.data.armatures.new(name={name!r})")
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
                  "Speaker": "SPEAKER"}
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
                    _gname = _gn if _gn else "Gruppe" + str(_gi)
                    ap(f"{ov}.vertex_groups.new(name={_gname!r})")
                _weights = _minfo.get("vgroup_weights") or []
                for _gi, _gn in enumerate(_desired0):
                    _gname = _gn if _gn else "Gruppe" + str(_gi)
                    _by_w = {}
                    for _vi, _wl in enumerate(_weights):
                        for _nr, _w in _wl:
                            if _nr == _gi:
                                _by_w.setdefault(_w, []).append(_vi)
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
            # Material slots of the object (if different from the mesh)
            for _si, _mn in info.get("material_links", []):
                ap(f"if len({ov}.material_slots) > {_si}:")
                ap(f"    {ov}.material_slots[{_si}].link = 'OBJECT'")
                ap(f"    {ov}.material_slots[{_si}].material = "
                   + (f"bpy.data.materials.get({_mn!r})" if _mn else "None"))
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
                    ap(f"{ov}.parent_type = 'BONE'")
                    ap(f"{ov}.parent_bone = {info['parent_bone']!r}")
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
                if not _ident:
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
                for _pk, _pv in (_pd.get("props") or {}).items():
                    if _pv is not None:
                        ap(f"try: {_pbv}[{_pk!r}] = {py_repr(_pv)}")
                        ap("except Exception: pass")
                _csh = _pd.get("custom_shape")
                if _csh and _csh in self._obj_vars:
                    ap(f"try: {_pbv}.custom_shape = {self._obj_vars[_csh]}")
                    ap("except Exception: pass")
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

    def _emit_constraint(self, ap, owner, var, con):
        what = f"Constraint '{con['name']}'"
        if not con.get("bpy_type"):
            self.warn(f"{what} ({con['class']}) is not exported.")
            return
        ap(f"{var} = _new({owner}.constraints, {con['bpy_type']!r})")
        self._emit_set(ap, var, [("name", con["name"])] + con["fields"], what)
        if con["bpy_type"] == "CHILD_OF" and con.get("inverse_matrix"):
            self._emit_matrix(ap, f"{var}.inverse_matrix", con["inverse_matrix"])
        if con["bpy_type"] == "ARMATURE":
            self.warn(f"{what}: the bone targets are not exported.")

    @staticmethod
    def _emit_matrix(ap, target, flat):
        """`flat` is column-major, as stored in the file."""
        rows = ", ".join(vec_repr(flat[i::4]) for i in range(4))
        ap(f"{target} = Matrix(({rows}))")

    def _emit_gn_inputs(self, ap, mv, mod):
        """Geometry Nodes modifier inputs, by position in the interface."""
        tree = self.node_groups.get((mod.get("refs") or {}).get("node_group"))
        if not tree:
            return
        ids = [s["identifier"] for s in tree.get("interface", [])
               if s.get("flag", 1) & 1]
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
                # Physics settings from the settings structs
                _set = mod.get("settings") or {}
                if _set and mod["class"] == "ClothModifierData":
                    _cmap = (
                        ("mass", "mass"), ("tension", "tension_stiffness"),
                        ("compression", "compression_stiffness"),
                        ("shear", "shear_stiffness"), ("bending", "bending_stiffness"),
                        ("tension_damp", "tension_damping"),
                        ("compression_damp", "compression_damping"),
                        ("shear_damp", "shear_damping"),
                        ("bending_damping", "bending_damping"),
                        ("Cvi", "air_damping"), ("goalspring", "pin_stiffness"),
                        ("stepsPerFrame", "quality"), ("fluid_density", "fluid_density"),
                        ("collider_friction", "collider_friction"),
                        ("density_target", "density_target"),
                        ("density_strength", "density_strength"),
                        ("shrink_min", "shrink_min"), ("shrink_max", "shrink_max"),
                        ("target_volume", "target_volume"),
                        ("pressure_factor", "pressure_factor"),
                        ("uniform_pressure_force", "uniform_pressure_force"),
                        ("timescale", "time_scale"), ("voxel_cell_size", "voxel_cell_size"),
                        ("max_tension", "tension_stiffness_max"),
                        ("max_compression", "compression_stiffness_max"),
                        ("max_shear", "shear_stiffness_max"),
                    )
                    ap("try:")
                    for _df, _ra in _cmap:
                        _sv = _set.get(_df)
                        if isinstance(_sv, (int, float)) and not isinstance(_sv, bool):
                            ap(f"    if hasattr({mv}.settings, {_ra!r}): {mv}.settings.{_ra} = {fnum(_sv)}")
                    if _set.get("solver_type") in (0, 1):
                        _st = "RATE" if _set["solver_type"] == 0 else "GIELSEL"
                        ap(f"    if hasattr({mv}.settings, 'solver_type'): {mv}.settings.solver_type = {_st!r}")
                    for _df, _ra in (("vgroup_mass", "vertex_group_mass"),
                                     ("vgroup_bend", "vertex_group_bending"),
                                     ("vgroup_struct", "vertex_group_structural_stiffness"),
                                     ("vgroup_shear", "vertex_group_shear_stiffness"),
                                     ("vgroup_shrink", "vertex_group_shrink"),
                                     ("vgroup_pressure", "vertex_group_pressure"),
                                     ("vgroup_intern", "vertex_group_intern")):
                        _gi = _set.get(_df)
                        if isinstance(_gi, int) and _gi > 0:
                            ap(f"    if hasattr({mv}.settings, {_ra!r}) and len({ov}.vertex_groups) >= {_gi}: {mv}.settings.{_ra} = {ov}.vertex_groups[{_gi - 1}].name")
                    ap("except Exception: pass")
                elif _set and mod["class"] in ("SoftBodyModifierData", "SoftbodyModifierData"):
                    _smap = (
                        ("nodemass", "mass"), ("physics_speed", "speed"),
                        ("colball", "ball_size"), ("mediafrict", "friction"),
                        ("grav", "gravity"), ("balldamp", "ball_damp"),
                        ("ballstiff", "ball_stiff"), ("fuzzyness", "fuzzy"),
                        ("shearstiff", "bend"), ("inspring", "shear"),
                        ("secondspring", "pull"), ("rklimit", "error_threshold"),
                    )
                    ap("try:")
                    for _df, _ra in _smap:
                        _sv = _set.get(_df)
                        if isinstance(_sv, (int, float)) and not isinstance(_sv, bool):
                            ap(f"    if hasattr({mv}.settings, {_ra!r}): {mv}.settings.{_ra} = {fnum(_sv)}")
                    _ct = SOFT_COLLISION_MAP.get(_set.get("sbc_mode"))
                    if _ct:
                        ap(f"    if hasattr({mv}.settings, 'collision_type'): {mv}.settings.collision_type = {_ct!r}")
                    for _df, _ra in (("namedVG_Mass", "vertex_group_mass"),
                                     ("namedVG_Spring_K", "vertex_group_spring"),
                                     ("namedVG_Softgoal", "vertex_group_goal")):
                        _sv = _set.get(_df)
                        if isinstance(_sv, str) and _sv:
                            ap(f"    if hasattr({mv}.settings, {_ra!r}): {mv}.settings.{_ra} = {_sv!r}")
                    ap("except Exception: pass")
                elif _set and mod["class"] == "ParticleSystemModifierData":
                    ap("try:")
                    ap(f"    _psys = {mv}.particle_system")
                    _pn = _set.get("_psys_name")
                    if _pn:
                        ap(f"    _psys.name = {_pn!r}")
                    ap("    _pss = _psys.settings")
                    _pmap = (
                        ("totpart", "count"), ("lifetime", "lifetime"),
                        ("sta", "frame_start"), ("end", "frame_end"),
                        ("size", "particle_size"), ("normfac", "normal_factor"),
                        ("mass", "mass"), ("dragfac", "drag_factor"),
                        ("dampfac", "damping"), ("randlife", "lifetime_random"),
                        ("brownfac", "brownian_factor"),
                    )
                    for _df, _ra in _pmap:
                        _sv = _set.get(_df)
                        if isinstance(_sv, (int, float)) and not isinstance(_sv, bool):
                            ap(f"    if hasattr(_pss, {_ra!r}): _pss.{_ra} = {fnum(_sv)}")
                    _rt = PARTICLE_RENDER_MAP.get(_set.get("ren_as"))
                    if _rt:
                        ap(f"    if hasattr(_pss, 'render_type'): _pss.render_type = {_rt!r}")
                    ap("except Exception: pass")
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
            ap(f"_use_action({owner}, {av})")
        users[slot] = owner
        for fc in curves:
            if not fc["keys"]:
                continue
            path, idx = fc["rna_path"], fc["array_index"]
            if fc.get("other_modifiers"):
                self.warn(f"Action '{name}', {path}[{idx}]: only Cycles "
                          "modifiers of F-Curves are exported.")
            ap(f"_keys({owner}, {av}, {path!r}, {idx}, [")
            for k in fc["keys"]:
                left, right = k.get("hl"), k.get("hr")
                ap(f"    ({fnum(k['frame'])}, {fnum(k['value'])}, "
                   f"{INTERP_MAP.get(k.get('ipo'), 'BEZIER')!r}, "
                   f"{EASING_MAP.get(k.get('easing'), 'AUTO')!r}, "
                   f"{vec_repr(left, 2) if left else None}, "
                   f"{vec_repr(right, 2) if right else None}, "
                   f"{HANDLE_MAP.get(k.get('h1'), 'FREE')!r}, "
                   f"{HANDLE_MAP.get(k.get('h2'), 'FREE')!r}),")
            tail = ", True" if fc.get("linear_extend") else ""
            if fc.get("cycles"):
                tail += f", cycles={fc['cycles']!r}"
            ap("]" + tail + ")")

    def _emit_driver(self, ap, owner, drv, path=None):
        id_types = {"OB": "OBJECT", "MA": "MATERIAL", "SC": "SCENE",
                    "ME": "MESH", "AR": "ARMATURE", "LA": "LIGHT",
                    "CA": "CAMERA", "WO": "WORLD", "CU": "CURVE",
                    "KE": "KEY", "NT": "NODETREE"}
        path = drv["rna_path"] if path is None else path
        variables = []
        for var in drv.get("variables", []):
            kind = DRIVER_VAR_TYPE_MAP.get(var["type_int"], "SINGLE_PROP")
            targets = []
            for t in var.get("targets", []):
                props = []
                code = int_val(t.get("idtype_int"))
                id_type = id_types.get(chr(code & 255) + chr(code >> 8 & 255))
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
           f"[{', '.join(variables)}])")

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
            act_name = info.get("action_name")
            act = self.actions.get(act_name) if act_name else None
            if act and act.get("fcurves"):
                ap(f"# Animation of '{info['name']}': Action '{act_name}'")
                self._emit_action(ap, ov, act_name, act, info.get("action_slot"))
                ap("")
            # Drivers of the object
            for drv in info.get("drivers", []):
                path = drv["rna_path"]
                idx = drv["array_index"]
                ap(f"# Driver of '{info['name']}': {path}[{idx}]")
                self._emit_driver(ap, ov, drv)
                ap("")
        used = {i.get("action_name") for i in self.objects_info}
        for var, anim in self._animated:
            if not anim:
                continue
            used.add(anim["action"])
            act = self.actions.get(anim["action"])
            if act and act.get("fcurves"):
                self._emit_action(ap, var, anim["action"], act, anim["slot"])
            for drv in anim["drivers"]:
                self._emit_driver(ap, var, drv)
        # Shape key animation and drivers (stored at the key data-block)
        for _mname, _minfo in self.meshes.items():
            _kact_name = _minfo.get("key_action")
            _kdrvs = _minfo.get("key_drivers") or []
            if not _kact_name and not _kdrvs:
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

            _act = self.actions.get(_kact_name) if _kact_name else None
            if _act and _act.get("fcurves"):
                ap(f"# Shape key animation of '{_mname}': Action '{_kact_name}'")
                self._emit_action(ap, f"{_ov}.data.shape_keys", _kact_name,
                                  _act, _minfo.get("key_slot"))
                ap("")
            for _drv in _kdrvs:
                ap(f"# Shape key driver of '{_mname}': {_drv['rna_path']}")
                self._emit_driver(ap, f"{_ov}.data.shape_keys", _drv)
                ap("")
        # Actions without an object, as a comment
        assigned = used | {m.get("key_action") for m in self.meshes.values()}
        for aname, act in self.actions.items():
            if aname not in assigned and act.get("fcurves"):
                ap(f"# Action '{aname}' (not used by an object):")
                for fc in act["fcurves"]:
                    ap(f"#   {fc['rna_path']}[{fc['array_index']}]: " +
                       ", ".join(f"F{fnum(k['frame'])}={fnum(k['value'])}"
                                 for k in fc["keys"][:20]) +
                       (" ..." if len(fc["keys"]) > 20 else ""))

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
            self._emit_set(ap, f"scene_{si}", fields + sc["fields"],
                           f"Scene '{sc['name']}'")
            if sc.get("world") in world_vars:
                ap(f"scene_{si}.world = {world_vars[sc['world']]}")
            ap("")

    # -- Wireframe preview (SVG) ----------------------------------------------

    def preview_svg(self, max_polys=900, mesh_name=None):
        """Shaded isometric preview of the largest mesh as SVG.
        Returns (svg|None, mesh name, vertices, polygons)."""
        if mesh_name is not None:
            mesh = self.meshes.get(mesh_name)
            if not mesh or not mesh.get("verts") or not mesh.get("polys"):
                return None, mesh_name, 0, 0
        else:
            cands = [m for m in self.meshes.values()
                     if m.get("verts") and m.get("polys")]
            if not cands:
                return None, None, 0, 0
            mesh = max(cands, key=lambda m: len(m["verts"]))
        verts = mesh["verts"]
        polys = []
        for poly in mesh["polys"]:
            idx = [i for i in poly if 0 <= i < len(verts)]
            if len(idx) >= 3 and len(set(idx)) == len(idx):
                polys.append(idx)
        if not polys:
            return None, mesh["name"], len(verts), 0
        if len(verts) > max_polys:
            verts, polys, _ = self._preview_downsample(
                verts, polys, None, max_polys, max_faces=max_polys * 2)

        def proj(v):
            x, y, z = float(v[0]), float(v[1]), float(v[2])
            return ((x - y) * 0.8660254, (x + y) * 0.5 - z)

        pts = [proj(v) for v in verts]
        minx = min(q[0] for q in pts)
        maxx = max(q[0] for q in pts)
        miny = min(q[1] for q in pts)
        maxy = max(q[1] for q in pts)
        W, H, PAD = 560, 380, 14
        spanx = (maxx - minx) or 1.0
        spany = (maxy - miny) or 1.0
        scale = min((W - 2 * PAD) / spanx, (H - 2 * PAD) / spany)
        ox = PAD + ((W - 2 * PAD) - spanx * scale) / 2 - minx * scale
        oy = PAD + ((H - 2 * PAD) - spany * scale) / 2 - miny * scale

        def sp(i):
            q = pts[i]
            return f"{q[0] * scale + ox:.1f},{q[1] * scale + oy:.1f}"

        import math as _m
        _L = (-0.45, -0.75, 0.7)
        _ll = _m.sqrt(sum(c * c for c in _L))
        L = tuple(c / _ll for c in _L)

        def face_normal(idx):
            nx = ny = nz = 0.0
            for a in range(len(idx)):
                p = verts[idx[a]]
                q = verts[idx[(a + 1) % len(idx)]]
                px, py, pz = float(p[0]), float(p[1]), float(p[2])
                qx, qy, qz = float(q[0]), float(q[1]), float(q[2])
                nx += (py - qy) * (pz + qz)
                ny += (pz - qz) * (px + qx)
                nz += (px - qx) * (py + qy)
            ln = _m.sqrt(nx * nx + ny * ny + nz * nz)
            if ln < 1e-12:
                return (0.0, 0.0, 1.0)
            return (nx / ln, ny / ln, nz / ln)

        def depth(idx):
            return sum(float(verts[i][0]) + float(verts[i][1])
                       + float(verts[i][2]) for i in idx) / len(idx)

        faces = []
        for idx in polys:
            n = face_normal(idx)
            inten = abs(n[0] * L[0] + n[1] * L[1] + n[2] * L[2])
            g = int(74 + 158 * inten)
            col = f"rgb({g - 6},{g + 2},{g + 14})"
            d = "M" + "L".join(sp(i) for i in idx) + "Z"
            faces.append((depth(idx), d, col))
        # Painter's algorithm: camera in direction (+x,+y,+z), distant faces
        # have the smaller sum -> draw in ascending order
        faces.sort(key=lambda t: t[0])
        paths = "".join(
            f'<path d="{d}" fill="{c}" stroke="rgba(0,0,0,0.28)" '
            f'stroke-width="0.7"/>' for _, d, c in faces)
        svg = (
            f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" '
            f'aria-label="Modell-Vorschau (schattiert)" '
            f'xmlns="http://www.w3.org/2000/svg">{paths}</svg>'
        )
        return svg, mesh["name"], len(verts), len(mesh["polys"])


    def _preview_mirror(self, verts, polys, pmats, modifiers):
        """Local Mirror modifier for the preview (axes from flag).

        Mirrors the geometry at the local origin planes; bisect, clip and
        merge are ignored (approximation). Nothing is mirrored with a mirror
        object."""
        try:
            axes = None
            for mod in modifiers or []:
                if not isinstance(mod, dict) or mod.get("class") != "MirrorModifierData":
                    continue
                if (mod.get("refs") or {}).get("mirror_object"):
                    continue
                _pr = mod.get("props") or {}
                if int_val(_pr.get("show_viewport"), 1) == 0:
                    continue
                _flag = int_val(_pr.get("flag"))
                axes = [k for k, _bit in enumerate((8, 16, 32)) if _flag & _bit] or [0]
                break
            if not axes:
                return verts, polys, pmats
            verts = [tuple(v) for v in verts]
            polys = [list(p) for p in polys]
            pmats = list(pmats) if pmats is not None else None
            for _a in axes:
                _off = len(verts)
                for _v in verts[:_off]:
                    _nv = list(_v)
                    _nv[_a] = -float(_nv[_a])
                    verts.append(tuple(_nv))
                polys.extend([[i + _off for i in reversed(_p)] for _p in polys])
                if pmats is not None:
                    pmats.extend(list(pmats))
            return verts, polys, pmats
        except Exception:
            return verts, polys, pmats
    def _preview_apply_modifiers(self, verts, polys, pmats, modifiers):
        """Apply the modifiers that matter for the preview in stack order
        (Mirror, Array, Subdivision; approximations for the preview only, the
        generated code contains the real modifiers)."""
        try:
            for mod in modifiers or []:
                if not isinstance(mod, dict):
                    continue
                _pr = mod.get("props") or {}
                if int_val(_pr.get("show_viewport"), 1) == 0:
                    continue
                _cls = mod.get("class")
                if _cls == "MirrorModifierData":
                    verts, polys, pmats = self._preview_mirror(
                        verts, polys, pmats, [mod])
                elif _cls == "ArrayModifierData":
                    verts, polys, pmats = self._preview_array(
                        verts, polys, pmats, mod)
                elif _cls == "SubsurfModifierData":
                    _lv = int_val(_pr.get("levels"), int_val(_pr.get("viewport_levels"), 1))
                    verts, polys, pmats = self._preview_subdivide(
                        verts, polys, pmats, _lv)
            return verts, polys, pmats
        except Exception:
            return verts, polys, pmats

    def _preview_array(self, verts, polys, pmats, mod):
        try:
            if (mod.get("refs") or {}).get("object"):
                return verts, polys, pmats  # fit to object: not in the preview
            _pr = mod.get("props") or {}
            if int_val(_pr.get("fit_type"), int_val(_pr.get("fitType"), 0)):
                return verts, polys, pmats
            _cnt = int_val(_pr.get("count"), 1)
            if _cnt <= 1 or not verts or not polys:
                return verts, polys, pmats
            _cnt = min(_cnt, 32)
            _const = _pr.get("constant_offset") or _pr.get("offset_constant")
            _rel = _pr.get("offset")
            _step = None
            if _const and len(_const) >= 3 and any(float(x) for x in _const[:3]):
                _step = [float(x) for x in _const[:3]]
            elif _rel and len(_rel) >= 3 and any(float(x) for x in _rel[:3]):
                _mn = [min(float(v[k]) for v in verts) for k in range(3)]
                _mx = [max(float(v[k]) for v in verts) for k in range(3)]
                _step = [float(_rel[k]) * (_mx[k] - _mn[k]) for k in range(3)]
            if not _step:
                return verts, polys, pmats
            _scale = _pr.get("scale") or (1, 1, 1)
            _sc = [float(_scale[k]) if k < len(_scale) else 1.0 for k in range(3)]
            if len(verts) * _cnt > 600000:
                _cnt = max(1, 600000 // max(1, len(verts)))
            if _cnt <= 1:
                return verts, polys, pmats
            _out_v = [tuple(v) for v in verts]
            _out_p = [list(p) for p in polys]
            _out_m = list(pmats) if pmats is not None else None
            _s = [1.0, 1.0, 1.0]
            for _k in range(1, _cnt):
                _s = [_s[i] * _sc[i] for i in range(3)]
                _off = len(_out_v)
                for _v in verts:
                    _out_v.append(tuple(
                        float(_v[i]) * _s[i] + _step[i] * _k for i in range(3)))
                for _p in polys:
                    _out_p.append([i + _off for i in _p])
                if _out_m is not None:
                    _out_m.extend(list(pmats))
            return _out_v, _out_p, _out_m
        except Exception:
            return verts, polys, pmats

    def _preview_subdivide(self, verts, polys, pmats, passes):
        """Linear subdivision (midpoints) for the preview."""
        try:
            passes = max(0, min(3, int(passes or 0)))
            verts = [tuple(v) for v in verts]
            polys = [list(p) for p in polys]
            pmats = list(pmats) if pmats is not None else None
            for _pass in range(passes):
                if not verts or not polys or len(verts) * 4 > 900000:
                    break
                _emid = {}
                _nv = list(verts)

                def _mid(_a, _b, _nv=_nv, _emid=_emid, _verts=verts):
                    _key = (_a, _b) if _a < _b else (_b, _a)
                    _j = _emid.get(_key)
                    if _j is None:
                        _j = len(_nv)
                        _emid[_key] = _j
                        _va, _vb = _verts[_a], _verts[_b]
                        _nv.append(tuple(
                            (float(_va[i]) + float(_vb[i])) / 2.0 for i in range(3)))
                    return _j

                _np = []
                _nm = [] if pmats is not None else None
                for _fi, _p in enumerate(polys):
                    if len(_p) < 3:
                        continue
                    _loop = []
                    for _k in range(len(_p)):
                        _loop.append(_p[_k])
                        _loop.append(_mid(_p[_k], _p[(_k + 1) % len(_p)]))
                    _faces = []
                    if len(_p) == 4:
                        _cx = sum(float(verts[i][0]) for i in _p) / 4.0
                        _cy = sum(float(verts[i][1]) for i in _p) / 4.0
                        _cz = sum(float(verts[i][2]) for i in _p) / 4.0
                        _c = len(_nv)
                        _nv.append((_cx, _cy, _cz))
                        _m0, _m1, _m2, _m3 = _loop[1], _loop[3], _loop[5], _loop[7]
                        _faces = [[_p[0], _m0, _c, _m3], [_m0, _p[1], _m1, _c],
                                  [_c, _m1, _p[2], _m2], [_m3, _c, _m2, _p[3]]]
                    elif len(_p) == 3:
                        _m0, _m1, _m2 = _loop[1], _loop[3], _loop[5]
                        _faces = [[_p[0], _m0, _m2], [_m0, _p[1], _m1],
                                  [_m2, _m1, _p[2]], [_m0, _m1, _m2]]
                    else:
                        _faces = [_loop]
                    _np.extend(_faces)
                    if _nm is not None:
                        _mv = pmats[_fi] if _fi < len(pmats) else 0
                        _nm.extend([_mv] * len(_faces))
                if not _np:
                    break
                verts, polys, pmats = _nv, _np, _nm
            return verts, polys, pmats
        except Exception:
            return verts, polys, pmats

    def _preview_downsample(self, verts, polys, pmats, target_verts, max_faces=None):
        try:
            return self._preview_downsample_inner(
                verts, polys, pmats, target_verts, max_faces=max_faces)
        except Exception:
            try:
                _t = int(target_verts or 0) * 2
            except Exception:
                _t = 0
            if _t > 0 and polys and len(polys) > _t:
                _step = len(polys) / float(_t)
                _sel = [int(i * _step) for i in range(_t)]
                return verts, [polys[k] for k in _sel], ([pmats[k] for k in _sel] if pmats is not None else None)
            return verts, polys, pmats

    def _preview_downsample_inner(self, verts, polys, pmats, target_verts, max_faces=None):
        """Voxel clustering for the preview.

        Taking every n-th face makes large meshes look like point clouds and
        small meshes lose almost all faces. Instead, vertices are merged in
        voxel cells and the polygons rebuilt on the cluster centers, so the
        surface stays closed. Returns (verts, polys, pmats); polys and pmats
        keep the same length.
        """
        try:
            target_verts = int(target_verts or 0)
        except Exception:
            target_verts = 0
        if target_verts <= 0 or not verts or len(verts) <= target_verts:
            return verts, polys, pmats
        nv = len(verts)
        mnx = min(float(v[0]) for v in verts)
        mxx = max(float(v[0]) for v in verts)
        mny = min(float(v[1]) for v in verts)
        mxy = max(float(v[1]) for v in verts)
        mnz = min(float(v[2]) for v in verts)
        mzz = max(float(v[2]) for v in verts)
        diag = max(mxx - mnx, mxy - mny, mzz - mnz)
        if diag <= 0:
            return verts, polys, pmats
        size = diag / math.sqrt(target_verts) * 0.7
        mapping = [0] * nv
        sums = None
        for _attempt in range(3):
            _mp = {}
            _reps = []
            _sx = []
            _sy = []
            _sz = []
            _ct = []
            _inv = 1.0 / size
            for _i in range(nv):
                _v = verts[_i]
                _x = float(_v[0]); _y = float(_v[1]); _z = float(_v[2])
                _key = (int((_x - mnx) * _inv) << 42) | (int((_y - mny) * _inv) << 21) | int((_z - mnz) * _inv)
                _j = _mp.get(_key)
                if _j is None:
                    _j = len(_sx)
                    _mp[_key] = _j
                    _reps.append(_i)
                    _sx.append(_x); _sy.append(_y); _sz.append(_z)
                    _ct.append(1)
                else:
                    _sx[_j] += _x; _sy[_j] += _y; _sz[_j] += _z
                    _ct[_j] += 1
                mapping[_i] = _j
            sums = (_sx, _sy, _sz, _ct, _reps)
            _actual = len(_sx)
            if _actual <= 0 or (_actual <= target_verts * 1.6 and _actual >= target_verts * 0.45):
                break
            size *= math.sqrt(_actual / float(target_verts))
            if size <= 0:
                break
        if sums is None:
            return verts, polys, pmats
        _sx, _sy, _sz, _ct, _reps = sums
        new_verts = [[round(_sx[_j] / _ct[_j], 5),
                      round(_sy[_j] / _ct[_j], 5),
                      round(_sz[_j] / _ct[_j], 5)] for _j in range(len(_sx))]
        # Dual faces: for each voxel representative one face from the cluster
        # centers of its neighbor vertices (sorted by angle around the vertex
        # normal). Remapped faces alone would collapse to points and lines in
        # dense quad grids (terrain) and leave holes; the dual faces cover the
        # surface completely.
        _rep_set = set(_reps)
        _rep_neigh = {}
        _rep_faces = {}
        for _fi in range(len(polys)):
            _poly = polys[_fi]
            for _i in _poly:
                if _i in _rep_set:
                    _lst = _rep_faces.get(_i)
                    if _lst is None:
                        _rep_faces[_i] = [_fi]
                        _rep_neigh[_i] = set(_poly)
                    else:
                        _lst.append(_fi)
                        _rep_neigh[_i].update(_poly)
        for _r in _rep_neigh:
            _rep_neigh[_r].discard(_r)
        new_polys = []
        new_pmats = [] if pmats is not None else None

        def _emit(_ids, _src_face):
            _ids = list(dict.fromkeys(_ids))
            if len(_ids) < 3:
                return False
            new_polys.append(_ids)
            if new_pmats is not None:
                new_pmats.append(pmats[_src_face] if _src_face < len(pmats) else 0)
            return True

        for _r in _reps:
            _faces_r = _rep_faces.get(_r) or []
            _neigh = _rep_neigh.get(_r) or set()
            if len(_neigh) >= 3 and _faces_r:
                _rv = verts[_r]
                _rx, _ry, _rz = float(_rv[0]), float(_rv[1]), float(_rv[2])
                _nx = _ny = _nz = 0.0
                for _fi in _faces_r:
                    _poly = polys[_fi]
                    _k = _poly.index(_r)
                    _pv = verts[_poly[_k - 1]]
                    _nvx = verts[_poly[(_k + 1) % len(_poly)]]
                    _ax, _ay, _az = float(_pv[0]) - _rx, float(_pv[1]) - _ry, float(_pv[2]) - _rz
                    _bx, _by, _bz = float(_nvx[0]) - _rx, float(_nvx[1]) - _ry, float(_nvx[2]) - _rz
                    _nx += _by * _az - _bz * _ay
                    _ny += _bz * _ax - _bx * _az
                    _nz += _bx * _ay - _by * _ax
                _nl = math.sqrt(_nx * _nx + _ny * _ny + _nz * _nz)
                if _nl > 1e-12:
                    _nx /= _nl; _ny /= _nl; _nz /= _nl
                    if abs(_nx) < 0.9:
                        _ax, _ay, _az = 1.0, 0.0, 0.0
                    else:
                        _ax, _ay, _az = 0.0, 1.0, 0.0
                    _t1x = _ny * _az - _nz * _ay
                    _t1y = _nz * _ax - _nx * _az
                    _t1z = _nx * _ay - _ny * _ax
                    _tl = math.sqrt(_t1x * _t1x + _t1y * _t1y + _t1z * _t1z) or 1.0
                    _t1x /= _tl; _t1y /= _tl; _t1z /= _tl
                    _t2x = _ny * _t1z - _nz * _t1y
                    _t2y = _nz * _t1x - _nx * _t1z
                    _t2z = _nx * _t1y - _ny * _t1x
                    _ang = []
                    for _nb in _neigh:
                        _bv = verts[_nb]
                        _dx = float(_bv[0]) - _rx; _dy = float(_bv[1]) - _ry; _dz2 = float(_bv[2]) - _rz
                        _ang.append((math.atan2(_dx * _t2x + _dy * _t2y + _dz2 * _t2z,
                                                _dx * _t1x + _dy * _t1y + _dz2 * _t1z), _nb))
                    _ang.sort(key=lambda t: t[0])
                    _ids = []
                    for _a2, _nb in _ang:
                        _j = mapping[_nb]
                        if not _ids or _ids[-1] != _j:
                            _ids.append(_j)
                    if len(_ids) > 1 and _ids[0] == _ids[-1]:
                        _ids.pop()
                    _emit(_ids, _faces_r[0])
            # representatives that are not covered are handled by the remap
            # below
            # Remapped original faces: dense for triangle meshes, sparse for
            # quad grids, where the dual faces above do the work.
        _remap = []
        _remap_m = [] if pmats is not None else None
        for _pi in range(len(polys)):
            _ids = []
            _bad = False
            for _i in polys[_pi]:
                if _i < 0 or _i >= nv:
                    _bad = True
                    break
                _j = mapping[_i]
                if not _ids or _ids[-1] != _j:
                    _ids.append(_j)
            if _bad:
                continue
            _ids = list(dict.fromkeys(_ids))
            if len(_ids) >= 3:
                _remap.append(_ids)
                if _remap_m is not None:
                    _remap_m.append(pmats[_pi] if _pi < len(pmats) else 0)
        _cap = int(2.4 * len(new_verts)) + 12
        if max_faces:
            _cap = min(_cap, max(0, int(max_faces) - len(new_polys)))
        if _cap <= 0:
            _remap = []
            if _remap_m is not None:
                _remap_m = []
        elif len(_remap) > _cap:
            _step = len(_remap) / float(_cap)
            _sel = [int(i * _step) for i in range(_cap)]
            _remap = [_remap[k] for k in _sel]
            if _remap_m is not None:
                _remap_m = [_remap_m[k] for k in _sel]
        new_polys.extend(_remap)
        if new_pmats is not None and _remap_m is not None:
            new_pmats.extend(_remap_m)
        return new_verts, new_polys, new_pmats

    def _preview_srgb(self, vals):
        out = []
        for k in range(3):
            try:
                c = float(vals[k])
            except Exception:
                c = 0.0
            if c <= 0.0:
                out.append(0)
                continue
            if c > 1.0:
                c = 1.0
            sv = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
            out.append(max(0, min(255, round(sv * 255))))
        return out

    def _preview_color(self, mat_name, seed_text):
        cache = getattr(self, "_pcol_cache", None)
        if cache is None:
            cache = self._pcol_cache = {}
        key = mat_name if mat_name else ("__mesh__:" + str(seed_text))
        if key in cache:
            return cache[key]
        col = None
        try:
            mi = self.materials.get(mat_name) if mat_name else None
            if mi:
                nt = mi.get("nodetree") or {}
                for nd in (nt.get("nodes") or []):
                    if "Principled" in str(nd.get("idname", "")):
                        for inp in (nd.get("inputs") or []):
                            if inp.get("name") == "Base Color":
                                dv = inp.get("default")
                                if dv and len(dv) >= 3:
                                    col = self._preview_srgb(dv)
                                break
                        break
                if col is None:
                    dc = mi.get("diffuse_color")
                    if dc and len(dc) >= 3:
                        col = self._preview_srgb(dc)
        except Exception:
            col = None
        if col is None:
            col = _PREVIEW_PALETTE[sum(str(seed_text).encode("utf-8", "ignore")) % len(_PREVIEW_PALETTE)]
        cache[key] = col
        return col

    def _preview_normals(self, verts, polys):
        nrms = [[0.0, 0.0, 0.0] for _ in verts]
        for po in polys:
            for fi in range(1, len(po) - 1):
                ia, ib, ic = po[0], po[fi], po[fi + 1]
                ax, ay, az = verts[ia]
                bx, by, bz = verts[ib]
                cx2, cy2, cz2 = verts[ic]
                ux, uy, uz = bx - ax, by - ay, bz - az
                vx, vy, vz = cx2 - ax, cy2 - ay, cz2 - az
                nx = uy * vz - uz * vy
                ny = uz * vx - ux * vz
                nz = ux * vy - uy * vx
                for ii in (ia, ib, ic):
                    nrms[ii][0] += nx
                    nrms[ii][1] += ny
                    nrms[ii][2] += nz
        out = []
        for nn in nrms:
            ll = math.sqrt(nn[0] * nn[0] + nn[1] * nn[1] + nn[2] * nn[2])
            if ll > 1e-12:
                out.append([round(nn[0] / ll, 4), round(nn[1] / ll, 4), round(nn[2] / ll, 4)])
            else:
                out.append([0.0, 0.0, 1.0])
        return out

    def _preview_geom(self, mesh_name=None, max_polys=900):
        """Geometry for the interactive viewer (JSON).

        Returns {'verts': [[x,y,z],...], 'polys': [[i,...],...], 'name': ...}
        or None. Reduced by voxel clustering (_preview_downsample), so that
        the mesh stays closed.
        """
        if mesh_name is not None:
            mesh = self.meshes.get(mesh_name)
            if not mesh or not mesh.get("verts") or not mesh.get("polys"):
                return None
        else:
            cands = [m for m in self.meshes.values()
                     if m.get("verts") and m.get("polys")]
            if not cands:
                return None
            mesh = max(cands, key=lambda m: len(m["verts"]))
        verts = mesh["verts"]
        _Mtx = None
        _pmods = None
        try:
            _by = {o["name"]: o for o in self.objects_info}
            for _oi in self.objects_info:
                if _oi.get("data_name") == mesh["name"]:
                    _Mtx = self._obj_world_matrix(_oi, _by)
                    _pmods = _oi.get("modifiers")
                    break
        except Exception:
            _Mtx = None
            _pmods = None
        polys = []
        _pmats = []
        _midx_all = mesh.get("material_indices") or []
        for _pi, poly in enumerate(mesh["polys"]):
            idx = [i for i in poly if 0 <= i < len(verts)]
            if len(idx) >= 3 and len(set(idx)) == len(idx):
                polys.append(idx)
                _pmats.append(int(_midx_all[_pi]) if _pi < len(_midx_all) else 0)
        if not polys:
            return None
        if _pmods:
            verts, polys, _pmats = self._preview_apply_modifiers(verts, polys, _pmats, _pmods)
        _target = max(600, min(6000, int(max_polys or 900) * 3))
        _wv, _wp, _wpm = self._preview_downsample(verts, polys, _pmats, _target, max_faces=int(max_polys or 900) * 6)
        new_verts = []
        for v in _wv:
            _vx, _vy, _vz = float(v[0]), float(v[1]), float(v[2])
            if _Mtx is not None:
                _vx, _vy, _vz = _m4_apply(_Mtx, (_vx, _vy, _vz))
            new_verts.append([round(_vx, 5), round(_vy, 5), round(_vz, 5)])
        _nrms = self._preview_normals(new_verts, _wp)
        _mats = mesh.get("materials") or []
        _pcols = []
        for _mi in (_wpm or []):
            _mn = _mats[_mi] if 0 <= _mi < len(_mats) else None
            _pcols.append(self._preview_color(_mn, mesh["name"]))
        return {"verts": new_verts, "polys": _wp, "norms": _nrms,
                "cols": _pcols, "name": mesh["name"]}
    def _obj_world_matrix(self, info, by_name, _depth=0):
        # 4x4 world matrix (tuple of 4 rows) from loc/rot/scale + parent chain.
        try:
            M = _obj_local_matrix(info)
        except Exception:
            return None
        pn = info.get("parent_name")
        if pn and _depth < 32:
            par = (by_name or {}).get(pn)
            if par is not None:
                PM = self._obj_world_matrix(par, by_name, _depth + 1)
                if PM is not None:
                    M = _m4_mul(PM, _m4_mul(_m4_from_flat16(info.get("parentinv")), M))
        return M

    def _scene_geom(self, max_polys=30000, max_verts=16000):
        # Whole-scene preview geometry: all mesh objects with world transforms.
        # The budget is distributed by the square root of the polygon count
        # with a minimum share, and meshes are reduced by voxel clustering.
        # Small meshes (walls, windows ...) stay visible this way.
        try:
            by_name = {}
            for info in (self.objects_info or []):
                by_name[info.get("name")] = info
            items = []
            for info in (self.objects_info or []):
                if info.get("bpy_type") != "MESH":
                    continue
                mesh = self.meshes.get(info.get("data_name") or "")
                if mesh and mesh.get("verts") and mesh.get("polys"):
                    items.append((mesh, self._obj_world_matrix(info, by_name),
                                  info.get("modifiers"), info.get("name")))
            if not items:
                for mesh in (self.meshes or {}).values():
                    if mesh and mesh.get("verts") and mesh.get("polys"):
                        items.append((mesh, None, None, mesh.get("name")))
            if not items:
                return None
            per = []
            for mesh, M, _pmods, _oname in items:
                verts = mesh["verts"]
                nv = len(verts)
                _midx_all = mesh.get("material_indices") or []
                polys = []
                pmats = []
                for _pi, poly in enumerate(mesh["polys"]):
                    idx = [i for i in poly if 0 <= i < nv]
                    if len(idx) < 3 or len(set(idx)) != len(idx):
                        continue
                    polys.append(idx)
                    pmats.append(int(_midx_all[_pi]) if _pi < len(_midx_all) else 0)
                if polys and _pmods:
                    verts, polys, pmats = self._preview_apply_modifiers(
                        verts, polys, pmats, _pmods)
                if polys:
                    per.append((mesh, M, verts, polys, pmats, _oname))
            if not per:
                return None
            n = len(per)
            _weights = [(len(p[3]) + 1) ** 0.35 for p in per]
            _tw = sum(_weights) or 1.0
            _min_share = min(300, max(24, int(max_verts) // max(1, n * 3)))
            targets = []
            for _idx in range(n):
                _t = int(max_verts * _weights[_idx] / _tw)
                _t = max(_t, _min_share)
                _t = min(_t, len(per[_idx][2]))
                targets.append(_t)
            _leftover = int(max_verts) - sum(targets)
            if _leftover > 0:
                _room = [i for i in range(n) if targets[i] < len(per[i][2])]
                if _room:
                    _share = _leftover // len(_room)
                    for i in _room:
                        targets[i] = min(len(per[i][2]), targets[i] + _share)
            _fmin = min(400, max(24, int(max_polys) // max(1, n * 3)))
            all_verts = []
            all_polys = []
            _all_pmats = []
            _all_face_obj = []
            for _mi3, ((mesh, M, verts, polys, pmats, _oname), _tgt) in enumerate(zip(per, targets)):
                _ft = int(max_polys * _weights[_mi3] / _tw)
                _ft = max(_ft, _fmin)
                _ft = min(_ft, max(len(polys), len(verts)))
                _dv, _dp, _dpm = self._preview_downsample(
                    verts, polys, pmats, _tgt, max_faces=_ft)
                base = len(all_verts)
                _mats_all = mesh.get("materials") or []
                for v in _dv:
                    x, y, z = float(v[0]), float(v[1]), float(v[2])
                    if M is not None:
                        x, y, z = _m4_apply(M, (x, y, z))
                    all_verts.append([round(x, 5), round(y, 5), round(z, 5)])
                for npo in _dp:
                    all_polys.append([base + j for j in npo])
                for _mi2 in (_dpm or []):
                    _all_pmats.append((_mats_all[_mi2] if 0 <= _mi2 < len(_mats_all) else None, mesh["name"]))
                for _npo in _dp:
                    _all_face_obj.append(_oname)
            if not all_polys:
                return None
            if len(all_polys) > max_polys:
                _step = len(all_polys) / float(max_polys)
                _sel = [int(i * _step) for i in range(max_polys)]
                all_polys = [all_polys[k] for k in _sel]
                _all_pmats = [_all_pmats[k] for k in _sel]
                _all_face_obj = [_all_face_obj[k] for k in _sel]
            _nrms = self._preview_normals(all_verts, all_polys)
            _pcols = [self._preview_color(_mn, _seed) for (_mn, _seed) in _all_pmats]
            return {"verts": all_verts, "polys": all_polys, "norms": _nrms,
                    "cols": _pcols, "face_obj": _all_face_obj,
                    "name": "Whole scene"}
        except Exception:
            return None


    def _scene_anim_geom(self, max_polys=30000, max_verts=16000):
        # Animated part of the scene for the preview in the browser: local
        # geometry of the animated mesh objects (and of their children, which
        # move along) and world matrices sampled per frame. Objects without
        # animation come from the static scene_preview; the UI hides the
        # objects listed here there (face_obj). Shape keys and drivers are not
        # considered (object transforms are enough for the preview).
        try:
            _paths = ("location", "rotation_euler", "rotation_quaternion",
                      "scale")
            animated = {}
            for info in (self.objects_info or []):
                act = self.actions.get(info.get("action_name") or "")
                if not act:
                    continue
                chans = {}
                for fc in act.get("fcurves", []):
                    if fc.get("rna_path") in _paths and fc.get("keys"):
                        _ks = []
                        _seen_fr = {}
                        for _k in sorted(fc["keys"], key=lambda k: k["frame"]):
                            _seen_fr[float(_k["frame"])] = _k
                        for _fr2 in sorted(_seen_fr):
                            _ks.append(_seen_fr[_fr2])
                        chans.setdefault(fc["rna_path"], {})[
                            int(fc.get("array_index", 0))] = _ks
                if chans:
                    animated[info["name"]] = chans
            if not animated:
                return None
            by_name = {i.get("name"): i for i in (self.objects_info or [])}
            children = {}
            for info in (self.objects_info or []):
                _pn = info.get("parent_name")
                if _pn:
                    children.setdefault(_pn, []).append(info["name"])
            include = []
            _seen = set()
            _stack = list(animated.keys())
            while _stack:
                _nm = _stack.pop()
                if _nm in _seen:
                    continue
                _seen.add(_nm)
                _inf = by_name.get(_nm)
                if _inf is not None and _inf.get("bpy_type") == "MESH":
                    include.append(_inf)
                _stack.extend(children.get(_nm, []))
            if not include:
                return None
            include.sort(key=lambda i: -len(
                (self.meshes.get(i.get("data_name") or "") or {}).get("polys") or []))
            include = include[:64]
            _sc = (self.scenes_info or [{}])[0] if getattr(
                self, "scenes_info", None) else {}
            f0 = int_val(_sc.get("frame_start"), 1)
            f1 = int_val(_sc.get("frame_end"), 250)
            if "frame_start" not in _sc:
                # No scene information (analysis only): take the range from the
                # keyframe times of the animated channels.
                _kf = []
                for _ch in animated.values():
                    for _per in _ch.values():
                        for _ks in _per.values():
                            if _ks:
                                _kf.append(float(_ks[0]["frame"]))
                                _kf.append(float(_ks[-1]["frame"]))
                if _kf:
                    f0 = int(min(_kf))
                    f1 = int(max(_kf))
            if f1 < f0:
                f1 = f0
            _fps = float(_sc.get("fps") or 24) / float(_sc.get("fps_base") or 1.0)
            step = max(1, (f1 - f0 + 179) // 180) if f1 > f0 else 1
            frames = list(range(f0, f1 + 1, step))
            if frames[-1] != f1:
                frames.append(f1)
            mats = {i["name"]: [] for i in include}
            for fr in frames:
                frame_by = dict(by_name)
                for nm, chans in animated.items():
                    base = by_name.get(nm)
                    if base is None:
                        continue
                    ov = dict(base)
                    if "location" in chans:
                        loc = list(_v3(base.get("loc"), (0, 0, 0)))
                        for ai, ks in chans["location"].items():
                            if 0 <= ai < 3:
                                v = _eval_fcurve_keys(ks, fr)
                                if v is not None:
                                    loc[ai] = v
                        ov["loc"] = tuple(loc)
                    if "scale" in chans:
                        sc2 = list(_v3(base.get("scale"), (1, 1, 1)))
                        for ai, ks in chans["scale"].items():
                            if 0 <= ai < 3:
                                v = _eval_fcurve_keys(ks, fr)
                                if v is not None:
                                    sc2[ai] = v
                        ov["scale"] = tuple(sc2)
                    if "rotation_euler" in chans:
                        rot = list(_v3(base.get("rot"), (0, 0, 0)))
                        for ai, ks in chans["rotation_euler"].items():
                            if 0 <= ai < 3:
                                v = _eval_fcurve_keys(ks, fr)
                                if v is not None:
                                    rot[ai] = v
                        ov["rot"] = tuple(rot)
                    if "rotation_quaternion" in chans:
                        qq = list(base.get("quat") or (1, 0, 0, 0))
                        for ai, ks in chans["rotation_quaternion"].items():
                            if 0 <= ai < 4:
                                v = _eval_fcurve_keys(ks, fr)
                                if v is not None:
                                    qq[ai] = v
                        ov["quat"] = tuple(qq)
                    frame_by[nm] = ov
                for inf in include:
                    M = self._obj_world_matrix(
                        frame_by.get(inf["name"], inf), frame_by)
                    if M is None:
                        M = _m4_identity()
                    mats[inf["name"]].append(
                        [round(float(M[r][c]), 5) for r in range(4) for c in range(4)])
            per = []
            for inf in include:
                mesh = self.meshes.get(inf.get("data_name") or "")
                if not mesh or not mesh.get("verts") or not mesh.get("polys"):
                    continue
                verts = mesh["verts"]
                nv = len(verts)
                _midx_all = mesh.get("material_indices") or []
                polys = []
                pmats = []
                for _pi, poly in enumerate(mesh["polys"]):
                    idx = [i for i in poly if 0 <= i < nv]
                    if len(idx) < 3 or len(set(idx)) != len(idx):
                        continue
                    polys.append(idx)
                    pmats.append(int(_midx_all[_pi]) if _pi < len(_midx_all) else 0)
                if polys and inf.get("modifiers"):
                    verts, polys, pmats = self._preview_apply_modifiers(
                        verts, polys, pmats, inf["modifiers"])
                if polys:
                    per.append((inf, mesh, verts, polys, pmats))
            if not per:
                return None
            _weights = [(len(p[3]) + 1) ** 0.35 for p in per]
            _tw = sum(_weights) or 1.0
            objects = []
            for (inf, mesh, verts, polys, pmats), _w in zip(per, _weights):
                _tgt = max(24, int(max_verts * _w / _tw))
                _tgt = min(_tgt, len(verts))
                _ft = int(max_polys * _w / _tw)
                _ft = min(_ft, max(len(polys), len(verts)))
                _dv, _dp, _dpm = self._preview_downsample(
                    verts, polys, pmats, _tgt, max_faces=_ft)
                _mats_all = mesh.get("materials") or []
                _pcols = [self._preview_color(
                    (_mats_all[_mi2] if 0 <= _mi2 < len(_mats_all) else None),
                    mesh["name"]) for _mi2 in (_dpm or [])]
                objects.append({
                    "name": inf["name"],
                    "verts": [[round(float(v[0]), 5), round(float(v[1]), 5),
                               round(float(v[2]), 5)] for v in _dv],
                    "polys": [list(p) for p in _dp],
                    "cols": _pcols,
                    "mats": mats.get(inf["name"]) or [],
                })
            objects = [o for o in objects if o["polys"] and o["mats"]]
            if not objects:
                return None
            return {"start": f0, "end": f1, "step": step, "fps": _fps,
                    "objects": objects}
        except Exception:
            return None

    # -- Statistics -----------------------------------------------------------
    def stats(self):
        _pv, _pm, _pvv, _pvp = self.preview_svg()
        _cands = sorted(
            [m for m in self.meshes.values()
             if m.get("verts") and m.get("polys")],
            key=lambda m: -len(m["verts"]))
        _previews = {}
        for _m2 in _cands[:6]:
            if _m2["name"] == _pm and _pv:
                _previews[_m2["name"]] = _pv
                continue
            _s2, _n2, _v2, _p2 = self.preview_svg(mesh_name=_m2["name"], max_polys=700)
            if _s2:
                _previews[_m2["name"]] = _s2
        _preview_names = [m["name"] for m in _cands[:12]]
        _previews_data = {}
        for _m2 in _cands[:6]:
            _g = self._preview_geom(
                mesh_name=_m2["name"],
                max_polys=900 if _m2["name"] == _pm else 700)
            if _g:
                _previews_data[_m2["name"]] = _g
        _preview_data = _previews_data.get(_pm) if _pm else None
        if _preview_data is None:
            _preview_data = self._preview_geom(max_polys=900)
        _scene = self._scene_geom()
        if _scene:
            _preview_data = _scene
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
            "preview_svg": _pv,
            "preview_mesh": _pm,
            "preview_vertices": _pvv,
            "preview_polygons": _pvp,
            "preview_meshes": _preview_names,
            "previews": _previews,
            "preview_data": _preview_data,
            "previews_data": _previews_data,
            "scene_preview": _scene,
            "scene_anim": self._scene_anim_geom(),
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
        s = s[:max_len] + " ... (gekuerzt)"
    # safe for comments: no line breaks
    return s.replace("\n", " ")


def analyze_blend(data, filename="scene.blend"):
    """Look into a .blend without decoding its geometry: version, number of
    objects, meshes, materials, vertices and polygons, images (with the size
    of packed files), animation. The UI uses it to preset the options."""
    exp = BlendExporter(data, filename=filename, options={})
    try:
        exp.open()
        bf = exp.bf
        tn = bf.index.type_names
        structs = bf.index.structures
        counts = {}
        totvert = 0
        totpoly = 0
        _mesh_cands = []
        images = []
        has_anim = False
        unreadable = 0
        for h, _o in bf.blocks:
            t = tn[structs[h.sdna][0]]
            counts[t] = counts.get(t, 0) + 1
            if t == "Mesh":
                try:
                    m = bf._from_address(h.addr)
                    _tv = int_val(safe_get(m, "totvert"))
                    totvert += _tv
                    totpoly += int_val(safe_get(m, "totpoly"))
                    _mesh_cands.append((_tv, h.addr))
                except Exception:
                    unreadable += 1
            elif t == "Image":
                try:
                    im = exp.extract_image(bf._from_address(h.addr))
                    packed = im.get("packed")
                    images.append({"name": im["name"],
                                   "packed": packed is not None,
                                   "size": len(packed or b"")})
                except Exception:
                    unreadable += 1
            elif t == "Object" and not has_anim:
                try:
                    adt = bf._from_address(h.addr)
                    if ptr_of(adt, "adt"):
                        has_anim = True
                except Exception:
                    unreadable += 1
        _pv_data = None
        _pv_all = {}
        _pv_names = []
        _scene = None
        _scene_anim = None
        try:
            _cum_v = 0
            for _tv2, _addr in sorted(_mesh_cands, key=lambda t: -t[0]):
                try:
                    exp.extract_mesh(bf._from_address(_addr))
                    _cum_v += int(_tv2 or 0)
                except Exception:
                    unreadable += 1
                if _cum_v >= _env_int("BLEND2CODE_ANALYZE_MAX_VERTS", 1500000):
                    break
            # Read materials (colors for the preview)
            for _h2, _o2 in bf.blocks:
                if tn[structs[_h2.sdna][0]] != "Material":
                    continue
                try:
                    exp.extract_material(bf._from_address(_h2.addr))
                except Exception:
                    unreadable += 1
            # Read actions (animation preview)
            for _h3, _o3 in bf.blocks:
                if tn[structs[_h3.sdna][0]] != "bAction":
                    continue
                try:
                    exp.extract_action(bf._from_address(_h3.addr))
                except Exception:
                    unreadable += 1
            # Minimal object infos first, so previews use world transforms
            for _h, _o in bf.blocks:
                if tn[structs[_h.sdna][0]] != "Object":
                    continue
                try:
                    _ob = bf._from_address(_h.addr)
                    _ppar = ptr_of(_ob, "parent")
                    exp.objects_info.append({
                        "name": obj_name(safe_get(_ob, "id")),
                        "bpy_type": OBJ_TYPE_MAP.get(int_val(safe_get(_ob, "type"))) or "EMPTY",
                        "data_name": obj_name(safe_get(_ob, "data")) or None,
                        "loc": tuple(safe_get(_ob, "loc") or (0, 0, 0)),
                        "rot": tuple(safe_get(_ob, "rot") or (0, 0, 0)),
                        "quat": tuple(safe_get(_ob, "quat") or (1, 0, 0, 0)),
                        "rotmode": int_val(safe_get(_ob, "rotmode"), 1),
                        "rot_axis": tuple(safe_get(_ob, "rotAxis") or (0, 0, 1)),
                        "rot_angle": safe_get(_ob, "rotAngle") or 0.0,
                        "dloc": tuple(safe_get(_ob, "dloc") or (0, 0, 0)),
                        "drot": tuple(safe_get(_ob, "drot") or (0, 0, 0)),
                        "dsize": tuple(safe_get(_ob, "dscale") or (1, 1, 1)),
                        "scale": tuple(safe_get(_ob, "size") or (1, 1, 1)),
                        "parent_name": (exp.reader.name_from_ptr(_ppar) if _ppar else None),
                        "action_name": (lambda _adt2: (obj_name(exp.reader.obj_from_addr(ptr_of(_adt2, "action"))) if _adt2 is not None and ptr_of(_adt2, "action") else None))(safe_get(_ob, "adt")),
                        "parentinv": tuple(safe_get(_ob, "parentinv") or ()),
                    })
                except Exception:
                    unreadable += 1
            _cands2 = sorted(
                [m for m in exp.meshes.values()
                 if m.get("verts") and m.get("polys")],
                key=lambda m: -len(m["verts"]))
            for _m2 in _cands2[:6]:
                _g = exp._preview_geom(mesh_name=_m2["name"], max_polys=900)
                if _g:
                    _pv_all[_m2["name"]] = _g
            _pv_names = [m["name"] for m in _cands2 if m["name"] in _pv_all]
            if _pv_all:
                _pv_data = _pv_all.get(_pv_names[0]) if _pv_names else None
                if _pv_data is None:
                    _pv_data = next(iter(_pv_all.values()))
            try:
                _scene = exp._scene_geom()
            except Exception:
                unreadable += 1
            try:
                _scene_anim = exp._scene_anim_geom()
            except Exception:
                unreadable += 1
        except Exception:
            unreadable += 1  # the numbers above are still right
        _result = {
            "version": exp.version_str,
            "file_size": len(data),
            "objects": counts.get("Object", 0),
            "meshes": counts.get("Mesh", 0),
            "materials": counts.get("Material", 0),
            "vertices": totvert,
            "polygons": totpoly,
            "images": images,
            "images_count": len(images),
            "images_packed": sum(1 for i in images if i["packed"]),
            "images_packed_size": sum(i["size"] for i in images),
            "has_animation": bool(has_anim or counts.get("bAction", 0)),
            "actions": counts.get("bAction", 0),
            "curves": counts.get("Curve", 0),
            "texts": counts.get("Text", 0),
            # parts missing in the preview because they could not be read
            "unreadable": unreadable,
        }
        if _scene:
            _pv_data = _scene
        _result["preview_data"] = _pv_data
        _result["previews_data"] = _pv_all
        _result["scene_preview"] = _scene
        _result["scene_anim"] = _scene_anim
        _result["preview_meshes"] = _pv_names
        _result["preview_mesh"] = _pv_data["name"] if _pv_data else None
        return _result
    finally:
        exp.close()


def export_blend_to_code(data, filename="scene.blend", options=None, progress=None):
    """Main entry: bytes -> (code, stats)"""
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
    _emit(90, "Preparing preview")
    st = exp.stats()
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
        _pv = _a.pop("preview_data", None)
        if isinstance(_pv, dict):
            _a["preview_data_verts"] = len(_pv.get("verts") or [])
            _a["preview_data_polys"] = len(_pv.get("polys") or [])
        _pv = _a.pop("scene_preview", None)
        if isinstance(_pv, dict):
            _a["scene_preview_verts"] = len(_pv.get("verts") or [])
            _a["scene_preview_polys"] = len(_pv.get("polys") or [])
        _pv = _a.pop("scene_anim", None)
        if isinstance(_pv, dict):
            _a["scene_anim_objects"] = len(_pv.get("objects") or [])
            _a["scene_anim_start"] = _pv.get("start")
            _a["scene_anim_end"] = _pv.get("end")
        _pv = _a.pop("previews_data", None)
        if isinstance(_pv, dict):
            _a["previews_data"] = {kk: {"verts": len(vv.get("verts") or []),
                                        "polys": len(vv.get("polys") or [])}
                                   for kk, vv in _pv.items() if isinstance(vv, dict)}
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
  .preview-card svg { display:block; width:100%; height:auto; }
  #previewCanvas { display:block; width:100%; touch-action:none; cursor:grab; border-radius:8px; user-select:none; -webkit-user-select:none; }
  #previewCanvas:active { cursor:grabbing; }
  .preview-card .cap { font-size:12.5px; color:#8b8b96; margin-top:8px; text-align:center; }
  .preview-card .cap b { color:#f0f0f4; }
  .preview-tools { display:flex; gap:8px; align-items:center; margin-bottom:10px;
                   font-size:13px; color:#9c9ca6; flex-wrap:wrap; }
  #previewSvg.wire path { fill:none !important; stroke:#f5792a !important;
                          stroke-width:0.8 !important; opacity:0.9; }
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
        <button id="resetViewBtn" class="secondary" type="button" style="display:none">Reset view</button>
      </div>
      <div id="previewSvg"></div>
      <canvas id="previewCanvas" style="display:none" tabindex="0" aria-label="3D preview: drag to orbit, mouse wheel to zoom, arrow keys to rotate" title="Drag to orbit · wheel to zoom · Shift+drag to pan"></canvas>
      <div id="animControls" style="display:none;align-items:center;gap:8px;margin-top:6px">
        <button id="animPlayBtn" type="button" style="flex:0 0 auto">▶ Play</button>
        <input id="animSlider" type="range" min="0" max="0" value="0" step="1" style="flex:1 1 auto" aria-label="Animation frame">
        <span id="animLabel" class="small" style="flex:0 0 auto"></span>
      </div>
      <div class="cap">Model preview (shaded) · Mesh <b id="previewMesh"></b><span id="previewHint" style="display:none"> · Drag = orbit · Wheel = zoom · Shift+drag = pan · Double-click = reset</span></div>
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
  function fmt(n){ return n.toLocaleString('en-US'); }

  var currentFiles = [], batchCodes = {}, previewsData = {}, lastPreviewSvg = null, viewMode = 0, parseErrors = [];
  var previewsGeom = {}, previewGeomMain = null, curGeom = null, curView = null, geomCenter = null, geomRadius = 1, canvasMode = false, sceneGeom = null, geomMin = null, geomMax = null;
  var sceneAnim = null, animIdx = 0, animPos = 0, animPlaying = false, animRafId = null, animLastTs = 0, curIsScenePreview = false;
  var animMergedCache = { key: -2, g: null };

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
        if (res.j.preview_data || res.j.previews_data){
          setupPreview({
            preview_mesh: res.j.preview_mesh,
            preview_meshes: res.j.preview_meshes,
            preview_data: res.j.preview_data,
            previews_data: res.j.previews_data,
            scene_preview: res.j.scene_preview,
            scene_anim: res.j.scene_anim,
            previews: {}, preview_svg: null,
            preview_vertices: null, preview_polygons: null
          });
        }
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
    previewsData = {};
    previewsGeom = {};
    previewGeomMain = null;
    curGeom = null;
    canvasMode = false;
    lastPreviewSvg = null;
    var previewDone = false;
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
          if (!previewDone && res.j.stats && (res.j.stats.preview_svg || res.j.stats.preview_data)){
            setupPreview(res.j.stats);
            previewDone = true;
          }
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
      if (w.length){ warnEl.textContent = 'Notes:\n' + w.join('\n'); warnEl.style.display = 'block'; }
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
  function setupPreview(s){
    previewsData = s.previews || {};
    previewsGeom = s.previews_data || {};
    previewGeomMain = s.preview_data || null;
    sceneGeom = s.scene_preview || (s.preview_mesh === 'Whole scene' ? previewGeomMain : null);
    sceneAnim = s.scene_anim || null;
    animIdx = 0; animPos = 0; animMergedCache.key = -2;
    if (animPlaying) setAnimPlaying(false);
    initAnimControls();
    lastPreviewSvg = s.preview_svg;
    var sel = document.getElementById('previewSel');
    sel.innerHTML = '';
    var names = ((s.preview_meshes && s.preview_meshes.length) ? s.preview_meshes : [s.preview_mesh])
      .filter(function(nm){ return !!nm; });
    if (!names.length){ document.getElementById('previewCard').style.display = 'none'; return; }
    names.forEach(function(nm){
      var op = document.createElement('option');
      op.value = nm; op.textContent = nm;
      sel.appendChild(op);
    });
    if (sceneGeom){
      var sop = document.createElement('option');
      sop.value = '__scene__'; sop.textContent = 'Whole scene';
      sel.insertBefore(sop, sel.firstChild);
    }
    document.getElementById('previewCard').style.display = 'block';
    document.getElementById('previewMesh').textContent = '\'' + (s.preview_mesh || '?') + '\''
      + (s.preview_vertices ? ' · ' + fmt(s.preview_vertices) + ' Vertices · ' + fmt(s.preview_polygons) + ' Polygons' : '');
    showPreview(sceneGeom ? '__scene__' : (s.preview_mesh || names[0]));
  }
  function showPreview(name){
    if (!name) return;
    document.getElementById('previewSel').value = name;
    var g = null;
    if (name === '__scene__') g = sceneGeom || previewGeomMain;
    else {
      g = (previewsGeom && previewsGeom[name]) || null;
      if (!g && previewGeomMain && previewGeomMain.name === name) g = previewGeomMain;
    }
    document.getElementById('previewMesh').textContent = (name === '__scene__')
      ? ('Whole scene' + (g && g.verts ? ' · ' + fmt(g.verts.length) + ' Vertices · ' + fmt(g.polys.length) + ' Polygons' : ''))
      : '\'' + name + '\'';
    var svgEl = document.getElementById('previewSvg');
    var cv = document.getElementById('previewCanvas');
    var hint = document.getElementById('previewHint');
    var rst = document.getElementById('resetViewBtn');
    if (g && g.verts && g.polys && g.polys.length){
      curGeom = g;
      curIsScenePreview = (name === '__scene__');
      if (curIsScenePreview && sceneAnim) curGeom = animMergedGeom(animIdx);
      canvasMode = true;
      prepGeom(g);
      resetView();
      svgEl.style.display = 'none';
      cv.style.display = 'block';
      if (hint) hint.style.display = 'inline';
      if (rst) rst.style.display = '';
      drawPreview();
      updateAnimUI();
      return;
    }
    canvasMode = false;
    curIsScenePreview = false;
    curGeom = null;
    cv.style.display = 'none';
    svgEl.style.display = '';
    if (hint) hint.style.display = 'none';
    if (rst) rst.style.display = 'none';
    var svg = (previewsData && previewsData[name]) || null;
    if (!svg && previewGeomMain && previewGeomMain.name === name) svg = lastPreviewSvg;
    svgEl.innerHTML = svg || '<div class="small">No preview available for this mesh.</div>';
    updateAnimUI();
  }
  // ---- Animation preview (whole scene with animated objects) ----
  function animObjSet(){
    var s = {};
    if (sceneAnim && sceneAnim.objects) sceneAnim.objects.forEach(function(o){ s[o.name] = true; });
    return s;
  }
  function animMergedGeom(idx){
    if (animMergedCache.key === idx && animMergedCache.g) return animMergedCache.g;
    var verts = [], polys = [], cols = [];
    var sg = sceneGeom, set = animObjSet();
    if (sg && sg.face_obj && sg.verts){
      var i, f;
      for (i = 0; i < sg.verts.length; i++) verts.push(sg.verts[i]);
      for (f = 0; f < sg.polys.length; f++){
        if (!set[sg.face_obj[f]]){ polys.push(sg.polys[f]); cols.push(sg.cols ? sg.cols[f] : null); }
      }
    }
    if (sceneAnim && sceneAnim.objects){
      sceneAnim.objects.forEach(function(ob){
        var m = ob.mats && ob.mats[idx]; if (!m) return;
        var base = verts.length, i, j, k, v;
        for (i = 0; i < ob.verts.length; i++){
          v = ob.verts[i];
          verts.push([
            m[0]*v[0] + m[1]*v[1] + m[2]*v[2] + m[3],
            m[4]*v[0] + m[5]*v[1] + m[6]*v[2] + m[7],
            m[8]*v[0] + m[9]*v[1] + m[10]*v[2] + m[11],
          ]);
        }
        for (j = 0; j < ob.polys.length; j++){
          var np = new Array(ob.polys[j].length);
          for (k = 0; k < np.length; k++) np[k] = ob.polys[j][k] + base;
          polys.push(np); cols.push(ob.cols ? ob.cols[j] : null);
        }
      });
    }
    var g = { verts: verts, polys: polys, cols: cols };
    animMergedCache = { key: idx, g: g };
    return g;
  }
  function animMaxIdx(){
    return (sceneAnim && sceneAnim.objects && sceneAnim.objects[0] && sceneAnim.objects[0].mats)
      ? sceneAnim.objects[0].mats.length - 1 : 0;
  }
  function setAnimFrame(idx){
    var mx = animMaxIdx();
    idx = Math.max(0, Math.min(mx, idx));
    animIdx = idx; animPos = idx;
    if (curIsScenePreview && canvasMode && sceneAnim){
      curGeom = animMergedGeom(idx);
      drawPreview();
    }
    var sl = document.getElementById('animSlider');
    if (sl) sl.value = idx;
    var lb = document.getElementById('animLabel');
    if (lb && sceneAnim) lb.textContent = 'Frame ' + (sceneAnim.start + idx * (sceneAnim.step || 1)) + ' / ' + sceneAnim.end;
  }
  function animLoop(ts){
    if (!animPlaying) return;
    if (!animLastTs) animLastTs = ts;
    var dt = (ts - animLastTs) / 1000; animLastTs = ts;
    var fps = (sceneAnim && sceneAnim.fps) || 24;
    var step = (sceneAnim && sceneAnim.step) || 1;
    animPos += dt * fps / step;
    if (animPos > animMaxIdx()) animPos = 0;
    var idx = Math.floor(animPos);
    if (idx !== animIdx) setAnimFrame(idx);
    animRafId = requestAnimationFrame(animLoop);
  }
  function setAnimPlaying(p){
    animPlaying = p;
    var btn = document.getElementById('animPlayBtn');
    if (btn) btn.textContent = p ? '\u275a\u275a Pause' : '\u25b6 Play';
    if (p){ animLastTs = 0; animRafId = requestAnimationFrame(animLoop); }
    else if (animRafId){ cancelAnimationFrame(animRafId); animRafId = null; }
  }
  function updateAnimUI(){
    var c = document.getElementById('animControls');
    var show = !!(sceneAnim && curIsScenePreview && canvasMode);
    if (c) c.style.display = show ? 'flex' : 'none';
    if (!show && animPlaying) setAnimPlaying(false);
    if (show && sceneAnim){
      var sl = document.getElementById('animSlider');
      if (sl){ sl.max = animMaxIdx(); sl.value = animIdx; }
      setAnimFrame(animIdx);
    }
  }
  function initAnimControls(){
    if (initAnimControls._done) return; initAnimControls._done = true;
    var b = document.getElementById('animPlayBtn');
    if (b) b.addEventListener('click', function(){ setAnimPlaying(!animPlaying); });
    var sl = document.getElementById('animSlider');
    if (sl) sl.addEventListener('input', function(){
      animPos = parseInt(sl.value, 10) || 0;
      setAnimFrame(animPos);
    });
  }
  // ---- Interactive 3D viewer (canvas: orbit / zoom / pan) ----
  var VIEW0_EL = 0.61548;  // ~35.26 degrees (isometric start view as in the SVG)
  function resetView(){
    curView = { az: Math.PI/4, el: VIEW0_EL, dist: 1, tx: 0, ty: 0, fit: true };
  }
  function prepGeom(g){
    var mn = [1e18,1e18,1e18], mx = [-1e18,-1e18,-1e18];
    g.verts.forEach(function(v){
      for (var k=0;k<3;k++){
        if (v[k] < mn[k]) mn[k] = v[k];
        if (v[k] > mx[k]) mx[k] = v[k];
      }
    });
    geomCenter = [(mn[0]+mx[0])/2, (mn[1]+mx[1])/2, (mn[2]+mx[2])/2];
    geomMin = mn.slice(); geomMax = mx.slice();
    var dx = mx[0]-mn[0], dy = mx[1]-mn[1], dz = mx[2]-mn[2];
    geomRadius = Math.sqrt(dx*dx + dy*dy + dz*dz)/2 || 1;
  }
  function fitTransform(W, H){
    var ca = Math.cos(curView.az), sa = Math.sin(curView.az);
    var ce = Math.cos(curView.el), se = Math.sin(curView.el);
    var mnx = 1e18, mxx = -1e18, mny = 1e18, mxy = -1e18;
    for (var i0 = 0; i0 < 2; i0++) for (var i1 = 0; i1 < 2; i1++) for (var i2 = 0; i2 < 2; i2++){
      var x = (i0 ? geomMax[0] : geomMin[0]) - geomCenter[0];
      var y = (i1 ? geomMax[1] : geomMin[1]) - geomCenter[1];
      var z = (i2 ? geomMax[2] : geomMin[2]) - geomCenter[2];
      var x1 = x * ca - y * sa;
      var y1 = x * sa + y * ca;
      var p0 = x1, p2 = y1 * se + z * ce;
      if (p0 < mnx) mnx = p0; if (p0 > mxx) mxx = p0;
      if (p2 < mny) mny = p2; if (p2 > mxy) mxy = p2;
    }
    var rx = Math.max(mxx - mnx, 1e-9), ry = Math.max(mxy - mny, 1e-9);
    var b = Math.min(W * 0.94 / rx, H * 0.92 / ry);
    return { base: b, ox: W / 2 - (mnx + mxx) / 2 * b, oy: H / 2 + (mny + mxy) / 2 * b };
  }
  function freezeFit(){
    if (!curView || !curView.fit || !curGeom) return;
    var cv = document.getElementById('previewCanvas');
    var W = cv.clientWidth || 560;
    var H = Math.round(Math.max(240, Math.min(430, W * 0.62)));
    var f = fitTransform(W, H);
    var def = Math.min(W, H) * 0.92 / (2 * geomRadius);
    if (def > 0) curView.dist = f.base / def;
    curView.tx = f.ox - W / 2;
    curView.ty = f.oy - H / 2;
    curView.fit = false;
  }
  function drawPreview(){
    if (!canvasMode || !curGeom || !curView) return;
    var cv = document.getElementById('previewCanvas');
    var W = cv.clientWidth || (cv.parentNode ? cv.parentNode.clientWidth : 560) || 560;
    var H = Math.round(Math.max(240, Math.min(430, W * 0.62)));
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var bw = Math.round(W*dpr), bh = Math.round(H*dpr);
    if (cv.width !== bw) cv.width = bw;
    if (cv.height !== bh) cv.height = bh;
    cv.style.height = H + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,W,H);
    var _bg = ctx.createLinearGradient(0, 0, 0, H);
    _bg.addColorStop(0, '#454e5e');
    _bg.addColorStop(1, '#15181e');
    ctx.fillStyle = _bg;
    ctx.fillRect(0, 0, W, H);
    var cx = geomCenter[0], cy = geomCenter[1], cz = geomCenter[2];
    var ca = Math.cos(curView.az), sa = Math.sin(curView.az);
    var ce = Math.cos(curView.el), se = Math.sin(curView.el);
    var verts = curGeom.verts, polys = curGeom.polys;
    var pts = new Array(verts.length);
    for (var i=0;i<verts.length;i++){
      var x = verts[i][0]-cx, y = verts[i][1]-cy, z = verts[i][2]-cz;
      var x1 = x*ca - y*sa;
      var y1 = x*sa + y*ca;
      pts[i] = [x1, y1*ce - z*se, y1*se + z*ce];
    }
    var base, ox, oy;
    if (curView.fit){
      var _f = fitTransform(W, H);
      base = _f.base; ox = _f.ox; oy = _f.oy;
    } else {
      base = Math.min(W,H) * 0.92 / (2*geomRadius) * curView.dist;
      ox = W/2 + curView.tx; oy = H/2 + curView.ty;
    }
    if (viewMode !== 1 && geomMin && geomMax){
      var _dz = geomMin[2] - geomCenter[2];
      ctx.save();
      ctx.fillStyle = 'rgba(0,0,0,0.38)';
      ctx.beginPath();
      ctx.ellipse(ox, oy - _dz * ce * base, geomRadius * base * 0.85, geomRadius * base * 0.22, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    var Lx=-0.45, Ly=-0.75, Lz=0.7, Ll=Math.sqrt(Lx*Lx+Ly*Ly+Lz*Lz);
    Lx/=Ll; Ly/=Ll; Lz/=Ll;
    var vcols = curGeom.cols || null;
    var vnrm = (curGeom.norms && curGeom.norms.length === verts.length) ? curGeom.norms : null;
    var vint = null;
    if (vnrm){
      var L2x = 0.62, L2y = -0.28, L2z = 0.42;
      var L2l = Math.sqrt(L2x*L2x + L2y*L2y + L2z*L2z);
      L2x /= L2l; L2y /= L2l; L2z /= L2l;
      vint = new Array(verts.length);
      for (var vi = 0; vi < verts.length; vi++){
        var nnx = vnrm[vi][0], nny = vnrm[vi][1], nnz = vnrm[vi][2];
        var _mx = nnx * ca - nny * sa;
        var _my = nnx * sa + nny * ca;
        var _mvx = _mx, _mvy = _my * ce - nnz * se, _mvz = _my * se + nnz * ce;
        var _d1 = _mvx * Lx + _mvy * Ly + _mvz * Lz; if (_d1 < 0) _d1 = 0;
        var _d2 = _mvx * L2x + _mvy * L2y + _mvz * L2z; if (_d2 < 0) _d2 = 0;
        var _vv = 0.30 + 0.72 * _d1 + 0.28 * _d2;
        vint[vi] = _vv > 1.25 ? 1.25 : _vv;
      }
    }
    var faces = [];
    for (var f=0;f<polys.length;f++){
      var idx = polys[f];
      var nx=0, ny=0, nz=0, dep=0;
      for (var a=0;a<idx.length;a++){
        var p = pts[idx[a]], q = pts[idx[(a+1)%idx.length]];
        nx += (p[1]-q[1])*(p[2]+q[2]);
        ny += (p[2]-q[2])*(p[0]+q[0]);
        nz += (p[0]-q[0])*(p[1]+q[1]);
        dep += p[1];
      }
      var inten;
      if (vint){
        var _sum = 0;
        for (var a2 = 0; a2 < idx.length; a2++) _sum += vint[idx[a2]];
        inten = _sum / idx.length;
      } else {
        var nl = Math.sqrt(nx*nx+ny*ny+nz*nz) || 1;
        var _dd = (nx/nl)*Lx + (ny/nl)*Ly + (nz/nl)*Lz;
        inten = _dd > 0 ? 0.30 + 0.95 * _dd : 0.30;
      }
      faces.push({ idx: idx, dep: dep/idx.length, inten: inten, fi: f });
    }
    faces.sort(function(a,b){ return b.dep - a.dep; });  // distant faces first
    var _doStroke = faces.length <= 9000;
    ctx.lineJoin = 'round';
    for (var f2=0;f2<faces.length;f2++){
      var fc = faces[f2], id2 = fc.idx;
      ctx.beginPath();
      for (var b=0;b<id2.length;b++){
        var pp = pts[id2[b]];
        var sx = ox + pp[0]*base, sy = oy - pp[2]*base;
        if (b === 0) ctx.moveTo(sx,sy); else ctx.lineTo(sx,sy);
      }
      ctx.closePath();
      if (viewMode === 1){
        ctx.strokeStyle = '#f5792a';
        ctx.lineWidth = 1;
        ctx.stroke();
      } else {
        var bc = (vcols && vcols[fc.fi]) ? vcols[fc.fi] : [128, 138, 158];
        var rr = Math.min(255, Math.round(bc[0] * fc.inten));
        var gg = Math.min(255, Math.round(bc[1] * fc.inten));
        var bb = Math.min(255, Math.round(bc[2] * fc.inten));
        ctx.fillStyle = 'rgb(' + rr + ',' + gg + ',' + bb + ')';
        ctx.fill();
        if (viewMode === 2){
          ctx.strokeStyle = 'rgba(255,140,40,0.9)';
          ctx.lineWidth = 0.9;
        } else if (_doStroke) {
          ctx.strokeStyle = 'rgba(0,0,0,0.28)';
          ctx.lineWidth = 0.7;
        }
        if (viewMode === 2 || _doStroke) ctx.stroke();
      }
    }
  }
  var pvPointers = {}, pvLast = null, pvPinch = 0, pvPan = false;
  function pvPos(e){
    var r = document.getElementById('previewCanvas').getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }
  function initViewer(){
    var cv = document.getElementById('previewCanvas');
    if (!cv) return;
    cv.addEventListener('contextmenu', function(e){ e.preventDefault(); });
    cv.addEventListener('pointerdown', function(e){
      freezeFit();
      try { cv.setPointerCapture(e.pointerId); } catch (err) {}
      pvPointers[e.pointerId] = pvPos(e);
      pvPan = !!(e.shiftKey || e.button === 2 || e.button === 1);
      if (Object.keys(pvPointers).length === 2){
        var ps = Object.values(pvPointers);
        pvPinch = Math.hypot(ps[0].x-ps[1].x, ps[0].y-ps[1].y);
      }
      pvLast = pvPos(e);
    });
    cv.addEventListener('pointermove', function(e){
      if (!pvPointers[e.pointerId] || !curView) return;
      var p = pvPos(e);
      pvPointers[e.pointerId] = p;
      var ids = Object.keys(pvPointers);
      if (ids.length === 2){
        var a = pvPointers[ids[0]], b = pvPointers[ids[1]];
        var d = Math.hypot(a.x-b.x, a.y-b.y);
        if (pvPinch > 0 && d > 0)
          curView.dist = Math.max(0.05, Math.min(25, curView.dist * d / pvPinch));
        pvPinch = d;
        if (pvLast){ curView.tx += (p.x - pvLast.x)/2; curView.ty += (p.y - pvLast.y)/2; }
      } else if (pvPan){
        if (pvLast){ curView.tx += p.x - pvLast.x; curView.ty += p.y - pvLast.y; }
      } else {
        if (pvLast){
          curView.az -= (p.x - pvLast.x) * 0.01;
          curView.el += (p.y - pvLast.y) * 0.01;
          var lim = 1.48;
          if (curView.el > lim) curView.el = lim;
          if (curView.el < -lim) curView.el = -lim;
        }
      }
      pvLast = p;
      drawPreview();
    });
    function pvUp(e){
      delete pvPointers[e.pointerId];
      pvPinch = 0;
      var ids = Object.keys(pvPointers);
      pvLast = ids.length ? pvPointers[ids[0]] : null;
    }
    cv.addEventListener('pointerup', pvUp);
    cv.addEventListener('pointercancel', pvUp);
    cv.addEventListener('wheel', function(e){
      if (!canvasMode || !curView) return;
      freezeFit();
      e.preventDefault();
      var f = Math.exp(-e.deltaY * 0.0012);
      curView.dist = Math.max(0.05, Math.min(25, curView.dist * f));
      drawPreview();
    }, { passive: false });
    cv.addEventListener('dblclick', function(){ resetView(); drawPreview(); });
    cv.addEventListener('keydown', function(e){
      if (!canvasMode || !curView) return;
      freezeFit();
      var step = 0.12, handled = true;
      if (e.key === 'ArrowLeft') curView.az -= step;
      else if (e.key === 'ArrowRight') curView.az += step;
      else if (e.key === 'ArrowUp') curView.el = Math.min(1.48, curView.el + step);
      else if (e.key === 'ArrowDown') curView.el = Math.max(-1.48, curView.el - step);
      else if (e.key === '+' || e.key === '=') curView.dist = Math.min(25, curView.dist * 1.15);
      else if (e.key === '-' || e.key === '_') curView.dist = Math.max(0.05, curView.dist / 1.15);
      else if (e.key === '0'){ resetView(); }
      else handled = false;
      if (handled){ e.preventDefault(); drawPreview(); }
    });
    var rst = document.getElementById('resetViewBtn');
    if (rst) rst.addEventListener('click', function(){ resetView(); drawPreview(); });
    window.addEventListener('resize', function(){ drawPreview(); });
  }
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
  initViewer();
  document.getElementById('previewSel').addEventListener('change', function(){ showPreview(this.value); });
  document.getElementById('wireBtn').addEventListener('click', function(){
    viewMode = (viewMode + 1) % 3;
    document.getElementById('previewSvg').classList.toggle('wire', viewMode === 1);
    if (canvasMode) drawPreview();
    this.textContent = viewMode === 0 ? 'Wireframe' : (viewMode === 1 ? 'Shaded + wire' : 'Shaded');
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
    _L.append("Analyze cap:   %d verts (env BLEND2CODE_ANALYZE_MAX_VERTS)"
              % _env_int("BLEND2CODE_ANALYZE_MAX_VERTS", 1500000))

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
                      % (_a.get("objects"), (_a.get("scene_preview") or {}).get("verts") and len((_a.get("scene_preview") or {}).get("verts") or []), _a.get("vertices")))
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
