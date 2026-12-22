#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
======================================================================
 Blend -> Code  (all-in-one file, build 22.12.2026 - with Blender 5.3 support)
======================================================================
 Just run:  python main.py
 -> starts the web server and opens the browser automatically.
 -> Upload a .blend file there, copy the code, paste it into an AI
    chat or run it directly in Blender. The output is code only.

 Alternatives:
    python main.py 8010             different port
    python main.py --no-browser     do not open the browser
    python main.py scene.blend      CLI: print code to stdout
    python main.py scene.blend -o out.py [--kompakt] [--rekonstruktiv]
        [--ohne-kommentare] [--ohne-auto-reduce] [--save-blend]
        [--target-verts N] [--weld] [--max-output-mb N] [--jobs N]

 Requirements: Python 3.10+ (standard library only).
 Zstd-compressed .blend files (modern Blender) are decoded
 automatically - built-in pure-Python decoder, nothing to install.
 When the web server starts, a missing optional 'zstandard' package
 is installed automatically via pip (faster decompression; disable
 with BLEND2CODE_NO_AUTOINSTALL=1).

 This file contains: the tinyblend SDNA parser (MIT license, see the
 comment before the parser code), the exporter and the web UI.
======================================================================
"""


# ======================================================================

# SDNA-Parser: tinyblend (MIT-Lizenz, Copyright Gabriel Dube)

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

        values = self.format.unpack(data)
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
        """Laenge des Datei-Headers: 12 (alt) oder der im neuen Header
        angegebene Wert (z.B. 17 ab Blender 5.0)."""
        if len(header) >= 9 and header[0:7] == b'BLENDER':
            _j = 7
            while _j < len(header) and 48 <= header[_j] <= 57:
                _j += 1
            if _j > 7:
                try:
                    return int(header[7:_j])
                except Exception:
                    pass
        return 12

    @staticmethod
    def _blend_format_version(header):
        """Datei-Formatversion: 1 = neuer Header (Blender >= 5.0), 0 = alt."""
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

        # Neuer Header (Blender >= 5.0):
        # "BLENDER" + <Headergroesse> + <Architektur> + <Formatversion 2-stellig>
        #         + <Endian> + <4-stellige Version, z.B. 0503 = 5.3>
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
            try:
                if len(_cache) > 8:
                    _cache.clear()
                _cache[_ckey] = _result
            except Exception:
                pass
        return _result


    def _parse_blocks(self):
        """
            Extract the file block headers from the file. 
            Return a list of extracted blocks and the index (aka SDNA) block

            Author: Gabriel Dube
        """
        handle = self.handle
        if getattr(self, 'blend_format_version', 0) >= 1:
            # Format v1 (Blender >= 5.0): 32-Byte-Kopf in der Reihenfolge
            # code(4s), sdna(i32), addr(u64), laenge(u64), anzahl(u64)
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
        for _block, _offset in self.blocks:
            if _block.addr == ptr:
                block, offset  = _block, _offset

        if offset is None:
            raise BlenderFileReadException('Cannot find the address {} in the blend file'.format(hex(ptr)))

        struct = self.index.structures[block.sdna]
        block_data = self._read_block(block, offset)
        _tname = self.index.type_names[struct.index]
        if _tname in _BASE_TYPES or _tname == 'raw_data' or len(struct.fields)==0:
            return block_data
        obj, _ = BlenderObjectFactory._build_objects(self, struct)
        if obj.FMT.format.size == 0:
            return block_data
        if block.count == 1:
            _o = obj(ref(self), block_data)
            try:
                _o._blk_off = offset
            except Exception:
                pass
            return _o
        else:
            ref_self = ref(self)
            step = obj.FMT.format.size
            _lst = [obj(ref_self, block_data[x:x+step]) for x in range(0, block.size, step)]
            for _i, _o in enumerate(_lst):
                try:
                    _o._blk_off = offset + _i * step
                except Exception:
                    pass
            return tuple(_lst)

    def _from_addresses(self, ptr_list):
        return [self._from_address(ptr) if ptr != 0 else None for ptr in ptr_list]

    @staticmethod
    def _get_file_handler(path):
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

# Exporter: .blend -> bpy-Code

# ======================================================================

# -*- coding: utf-8 -*-
"""
blend_to_code.py - .blend in bpy-Python-Code umwandeln.

Liest eine Blender-Datei (.blend, auch gzip-/zstd-komprimiert) aus und erzeugt
reinen Python-Code (bpy), den man 1:1 in einen KI-Chat kopieren kann.
Ohne Blender-Installation. SDNA-Parser: vendored "tinyblend" (MIT, siehe vendor/).

Verwendung (Kommandozeile):
    python3 blend_export.py datei.blend            # Code auf stdout
    python3 blend_export.py datei.blend -o aus.py   # in Datei schreiben
    python3 blend_export.py datei.blend --kompakt   # weniger Geometrie (chat-sicher)
"""

import sys
import os
import io
import gzip
import struct
import math
import re
import gc
import json
import tempfile
import warnings

warnings.filterwarnings("ignore")

# (tinyblend ist in dieser All-in-one-Datei oberhalb eingebettet)


class BlendExportError(Exception):
    pass


# ----------------------------------------------------------------------
# Kleine Helfer
# ----------------------------------------------------------------------

def safe_get(obj, attr, default=None):
    if obj is None:
        return default
    try:
        return getattr(obj, attr)
    except Exception:
        return default


def ptr_of(obj, attr):
    v = safe_get(obj, "ptr_" + attr, 0)
    return v if isinstance(v, int) else 0


def byte_val(v):
    """tinyblend liefert char-Felder als bytes der Laenge 1, uchar als int."""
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
    """bytes (char-Array) -> str bis zum ersten Nullbyte."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.split(b"\x00")[0].decode("utf-8", "replace")
    if isinstance(v, bytearray):
        return bytes(v).split(b"\x00")[0].decode("utf-8", "replace")
    if isinstance(v, int):
        return chr(v) if 0 < v < 128 else ""
    return str(v)


def id_field_name(idobj):
    """Name aus einem ID-Feld (2 Zeichen ID-Prefix + Name + Padding)."""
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
    """Name eines Datenblocks (Objekt mit verschachteltem ID-Feld oder direkt)."""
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
        # float32-Werte (fast alle Geometrie): kuerzeste Darstellung, die
        # nach float32-Rundung exakt denselben Wert ergibt. Blender speichert
        # Geometrie als float32, daher bleibt der Nachbau bitgenau - aber die
        # .py wird moeglichst klein (z.B. "30" statt "3e+01", "0" statt "0.0").
        # Ganzzahl-Literale sind fuer bpy unkritisch: from_pydata und
        # Float-Properties akzeptieren int und wandeln in float um.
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
    """Hash der Geometrie (Vertices+Polygone) zur Duplikat-Erkennung:
    identische Geometrie wird im Code nur einmal ausgegeben."""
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
                # EC hat das Ziel (Zeitbudget) nicht erreicht: das
                # Teilergebnis ist schon deutlich besser als das
                # Ausgangsnetz - Clustering reduziert von dort aus
                # schnell auf das Ziel.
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
        if not valid or len(npoly) < 3:
            continue
        key = tuple(npoly)
        if key in seen:
            continue
        seen.add(key)
        raw_polys.append(npoly)
        kept.append(fi)
        if rebuild_uv:
            for li in nloops:
                for uvi, (_nm, uv) in enumerate(uv_layers):
                    new_uv[uvi].append(uv[li])
    # Clustering-Ergebnis nutzen, wenn es tragfaehig ist (genug Faces und
    # Vertex-Budget eingehalten); sonst auf die Auswahl der groessten
    # Faces innerhalb des Budgets ausweichen.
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
        # Fallback: groesste Faces zuerst, bis das Vertex-Budget voll ist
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
    # Material-Index-Erhaltung: Beim Vergroebers fallen kleine Bauteile
    # (z.B. Zaunpfosten mit eigenem Material) komplett weg, wenn ihre
    # Faces auf Cluster anderer Materialien kollabieren. Fuer jeden im
    # Ergebnis verschwundenen Index ein vorhandenes Face (dessen Material
    # mehrfach vertreten ist) auf diesen Index umfaerben - das erhaelt
    # die Materialvielfalt mit minimalem sichtbarem Fehler.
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
                    # Kein exakter Kandidat: das naechste behaltene Face
                    # zur groessten verlorenen Flaeche dieses Materials
                    # umfaerben.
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
    """Kompakt-Modus: Zahlenreihen als zlib+Base64-Text in einer Variablen.

    row_texts: Iterator mit je einer Textzeile pro Element (Zahlen durch
    Leerzeichen getrennt). Erzeugt eine Zuweisung der Form:
        varname = [expr fuer _s in _zlib.decompress(_b64.b64decode(...))
                   .decode("ascii").split("|") wenn _s]
    (expr nutzt _s als die jeweilige Element-Zeile.)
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


def camel_to_bpy(stem):
    s = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", stem)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.upper()


# ----------------------------------------------------------------------
# Eingebetteter reiner Python-zstd-Dekoder (RFC 8478) als Fallback,
# damit zstd-komprimierte .blend-Dateien ganz ohne Installation laufen.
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
            raise _PzError("ungueltiger Rueckwaerts-Bitstream (Endmarke fehlt)")
        hb = data[-1].bit_length() - 1  # hoechstes gesetztes Bit = Sentinel
        self.d = data
        self.pos = (len(data) - 1) * 8 + hb  # naechstes zu lesendes Bit: pos-1

    def read(self, n):
        # Rueckwaerts: erstes gelesenes Bit ist das MSB des Wertes
        # (Werte werden vorwaerts LSB-first geschrieben, Rueckwaerts-Lesen kehrt um)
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
        # Peek n Bits; erstes gelesenes Bit = MSB (Huffman-Praefixcodes)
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
        raise _PzError("Accuracy_Log ungueltig")
    table_size = 1 << acc_log
    counts = []
    allocated = 0
    while allocated < table_size:
        remaining = table_size - allocated + 1  # max. dekodierter Wert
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
            raise _PzError("zu viele Symbole in FSE-Beschreibung")
        if prob == 0:
            while True:
                rep = fwd.read(2)
                counts.extend([0] * rep)
                if len(counts) > max_sym + 1:
                    raise _PzError("zu viele Symbole in FSE-Beschreibung")
                if rep < 3:
                    break
        else:
            allocated += prob if prob > 0 else 1
    return counts, acc_log


def _pz_fse_build_table(counts, acc_log):
    """Dekodiertabelle (Symbol, Num_Bits, Baseline) je Zustand aufbauen."""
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
    """Zwei interleaved FSE-States (fuer Huffman-Gewichte)."""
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
            raise _PzError("zu viele Huffman-Gewichte")
    return out


def _pz_huff_read_weights(data):
    """Huffman-Baum: Gewichte lesen + letztes Gewicht deduzieren."""
    if not data:
        raise _PzError("leere Huffman-Beschreibung")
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
            raise _PzError("ungueltige Huffman-Beschreibung")
        fwd = _PzFwdBits(data[1:])
        counts, acc_log = _pz_fse_read_ncount(fwd, max_sym=63, max_acc_log=6)
        table = _pz_fse_build_table(counts, acc_log)
        start = 1 + fwd.byte_pos()
        rev = _PzRevBits(data[start:1 + hb])
        weights = _pz_fse_decode_two_state(rev, table, acc_log)
        consumed = 1 + hb
    # Letztes Gewicht deduzieren ("naechste Zweierpotenz")
    total = 0
    for w in weights:
        if w > 0:
            total += 1 << (w - 1)
    if total == 0:
        raise _PzError("Huffman-Gewichte alle null")
    power = 1 << total.bit_length()  # kleinste Zweierpotenz > total
    last_contrib = power - total
    if last_contrib & (last_contrib - 1):
        raise _PzError("Huffman-Gewichte inkonsistent")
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
            raise _PzError("ungueltiger Huffman-Code")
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

# FSE-Tabellen-Cache fuer die Default-Verteilungen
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
    """Je nach Modus eine FSE-Tabelle lesen: (table, acc_log, neue_pos, table_obj)."""
    mode = kind[1]
    if mode == 0:  # Predefined
        table, acc = _pz_default_table(kind[0])
        return table, acc, pos, ("fse", table, acc)
    if mode == 1:  # RLE
        return None, 0, pos + 1, ("rle", data[pos])
    if mode == 3:  # Repeat
        if prev is None:
            raise _PzError("Repeat_Mode ohne vorherige Tabelle")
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
    # Huffman-komprimiert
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
            raise _PzError("Treeless-Literals ohne vorherige Huffman-Tabelle")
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
    """state: dict mit prev_huff, prev_ll, prev_of, prev_ml (pro Frame)."""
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
        # Symbole aus aktuellem Zustand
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
        # Ausfuehren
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
            raise _PzError("ungueltiger Offset 0")
        start = len(out) - offset
        if start < frame_start:
            raise _PzError("Offset vor Frame-Anfang")
        if offset >= ml_len:
            out += out[start:start + ml_len]
        else:
            pat = bytes(out[start:])
            q, r = divmod(ml_len, offset)
            out += pat * q + pat[:r]
        # Repeat-Historie nach RFC 8878, 3.1.1.5: Update abhaengig vom
        # Offset-CODE (nicht vom aufgeloesten Wert!). Nicht-Repeat-Codes
        # (of_val > 3, oder of_val == 3 bei ll == 0) schieben die History;
        # Repeat-Codes rotieren das gewaehlte Element an die Spitze.
        if of_val > 3 or (of_val == 3 and ll_len == 0):
            rep[2] = rep[1]
            rep[1] = rep[0]
            rep[0] = offset
        elif ll_len == 0:
            if of_val == 1:      # RO2 gewaehlt -> RO1/RO2 tauschen
                rep[1] = rep[0]
                rep[0] = offset
            else:                # of_val == 2: RO3 gewaehlt -> rotieren
                rep[2] = rep[1]
                rep[1] = rep[0]
                rep[0] = offset
        else:
            if of_val == 2:      # RO2 gewaehlt -> tauschen
                rep[1] = rep[0]
                rep[0] = offset
            elif of_val == 3:    # RO3 gewaehlt -> rotieren
                rep[2] = rep[1]
                rep[1] = rep[0]
                rep[0] = offset
            # of_val == 1: RO1 gewaehlt -> unveraendert
        # States updaten (LL, ML, OF) - nicht nach letzter Sequenz noetig
        if i < nb_seq - 1:
            if tobj_ll[0] == "fse":
                st_ll = t_ll[2][st_ll] + rev.read(t_ll[1][st_ll])
            if tobj_ml[0] == "fse":
                st_ml = t_ml[2][st_ml] + rev.read(t_ml[1][st_ml])
            if tobj_of[0] == "fse":
                st_of = t_of[2][st_of] + rev.read(t_of[1][st_of])
    out += literals[lit_pos:]
    return rep


def _pzstd_decompress(data):
    """Komplette zstd-Frame(s) dekodieren (ohne Dictionary-Unterstuetzung)."""
    out = bytearray()
    pos = 0
    n = len(data)
    while pos < n:
        if pos + 4 > n:
            raise _PzError("abgeschnittener Frame")
        magic = struct.unpack_from("<I", data, pos)[0]
        if 0x184D2A50 <= magic <= 0x184D2A5F:  # Skippable Frame
            size = struct.unpack_from("<I", data, pos + 4)[0]
            pos += 8 + size
            continue
        if magic != 0xFD2FB528:
            raise _PzError("kein zstd-Frame (Magic falsch)")
        pos += 4
        fh = data[pos]
        pos += 1
        fcs_flag = fh >> 6
        single_seg = (fh >> 5) & 1
        checksum = (fh >> 2) & 1
        did_flag = fh & 3
        did_size = (0, 1, 2, 4)[did_flag]
        if fcs_flag == 0:
            fcs_size = 1 if single_seg else 0
        elif fcs_flag == 1:
            fcs_size = 2
        elif fcs_flag == 2:
            fcs_size = 4
        else:
            fcs_size = 8
        if not single_seg:
            pos += 1  # Window Descriptor (Groesse hier nicht benoetigt)
        if did_size:
            did = int.from_bytes(data[pos:pos + did_size], "little")
            if did != 0:
                raise _PzError("Dictionary-zstd wird nicht unterstuetzt")
            pos += did_size
        pos += fcs_size
        frame_start = len(out)
        rep = [1, 4, 8]
        state = {}
        while True:
            bh = int.from_bytes(data[pos:pos + 3], "little")
            pos += 3
            last = bh & 1
            btype = (bh >> 1) & 3
            bsize = bh >> 3
            if btype == 0:
                out += data[pos:pos + bsize]
                pos += bsize
            elif btype == 1:
                out += bytes([data[pos]]) * bsize
                pos += 1
            elif btype == 2:
                rep = _pz_decode_block(data[pos:pos + bsize], out,
                                    frame_start, rep, state)
                pos += bsize
            else:
                raise _PzError("reserierter Blocktyp")
            if last:
                break
        if checksum:
            pos += 4
    return bytes(out)


def _zstd_decompress_any(data):
    """zstd-Dekomprimierung mit Fallback-Kette (schnell -> universell)."""
    # 1) Python >= 3.14: Stdlib compression.zstd
    try:
        from compression import zstd as _czstd
        return _czstd.decompress(data)
    except Exception:
        pass
    # 2) pip-Paket 'zstandard' (falls installiert: am schnellsten)
    try:
        import zstandard as _zsmod
        rdr = _zsmod.ZstdDecompressor().stream_reader(io.BytesIO(data))
        return rdr.read()
    except Exception:
        pass
    # 3) externes zstd-Programm auf dem System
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
    # 4) System-Bibliothek libzstd via ctypes (nur Ein-Frame-Streams)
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
    # 5) Eingebauter reiner Python-Dekoder (langsam, aber ueberall verfuegbar)
    return _pzstd_decompress(data)


def _magic_hint(data):
    """Erkennt das Dateiformat an den ersten Bytes (fuer Fehlermeldungen)."""
    if data[:4] == b"\x28\xb5\x2f\xfd":
        return "zstd"
    if data[:3] == b"\x1f\x8b\x08":
        return "gzip"
    if data[:6] == b"\xfd7zXZ\x00":
        return "xz/LZMA"
    if data[:4] == b"PK\x03\x04":
        return "ZIP"
    if data[:7] == b"BLENDER" and len(data) > 9 and 48 <= data[7] <= 57:
        return "BLENDER (neues Format ab Blender 5.0)"
    if data[:7] == b"BLENDER":
        return "BLENDER-Header (Architektur-/Endian-Byte ungueltig)"
    return "unbekannt"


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
    try:
        if len(_DECOMPRESS_CACHE) >= 4:
            _DECOMPRESS_CACHE.clear()
        _DECOMPRESS_CACHE[_key] = _out
    except Exception:
        pass
    return _out


def _decompress_blend_uncached(data):
    if data[:3] == b"\xef\xbb\xbf":  # UTF-8-BOM vor dem Header tolerieren
        data = data[3:]
    if data[:7] == b"BLENDER":
        return data
    if data[:3] == b"\x1f\x8b\x08":
        try:
            return gzip.decompress(data)
        except Exception as e:
            raise BlendExportError(f"Gzip-Dekomprimierung fehlgeschlagen: {e}")
    if data[:4] == b"\x28\xb5\x2f\xfd":  # zstd (Blender >= 4.x komprimiert)
        try:
            return _zstd_decompress_any(data)
        except BlendExportError:
            raise
        except Exception as e:
            raise BlendExportError(
                "Die .blend ist zstd-komprimiert, konnte aber nicht dekodiert "
                "werden (" + str(e) + "). Tipp: In Blender unkomprimiert "
                "speichern (Voreinstellungen > Speichern > Komprimieren "
                "ausschalten) oder 'pip install zstandard' installieren.")
    _is_xz = data[:6] == b"\xfd7zXZ\x00"
    _is_lzma = _is_xz or (len(data) > 13 and data[0] <= 224
                          and 4096 <= int.from_bytes(data[1:5], "little") < 2 ** 31)
    if _is_lzma:
        # xz/LZMA: alte Blender-Versionen (ca. 2.6x-4.1) komprimierten damit
        try:
            import lzma
            out = lzma.decompress(data)
            if out[:7] == b"BLENDER":
                return out
        except Exception as e:
            if _is_xz:
                raise BlendExportError(
                    f"LZMA-Dekomprimierung fehlgeschlagen: {e}")
    raise BlendExportError(
        "Keine gueltige .blend-Datei (falsches Format / kein BLENDER-Header). "
        f"Erkanntes Format: {_magic_hint(data)}; erste Bytes: {data[:16]!r}. "
        "Bitte die Original-.blend direkt aus Blender hochladen "
        "(nicht umbenannt oder durch andere Tools umgepackt).")


# ----------------------------------------------------------------------
# Enums / Mappings (empirisch gegen Blender 4.5 geprueft)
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
DRIVER_TYPE_MAP = {0: "AVERAGE", 1: "SCRIPTED", 2: "SUM"}
DRIVER_VAR_TYPE_MAP = {0: "SINGLE_PROP", 1: "TRANSFORM", 2: "ROTATION_DIFF", 3: "LOC_DIFF"}
INTERP_MAP = {0: "CONSTANT", 1: "LINEAR", 2: "BEZIER"}
HANDLE_MAP = {0: "FREE", 1: "AUTO", 2: "VECTOR", 3: "ALIGNED"}
SPLINE_TYPE_MAP = {0: "POLY", 1: "BEZIER", 2: "BSPLINE", 3: "NURBS", 4: "CARDINAL"}

MODIFIER_EXCEPTIONS = {
    "SubsurfModifierData": "SUBSURF",
    "MultiResModifierData": "MULTIRES",
    "SoftBodyModifierData": "SOFT_BODY",
    "SoftbodyModifierData": "SOFT_BODY",
    "LaplacianDeformModifierData": "LAPLACIANDEFORM",
}

# Modifier-Typen, die es in modernen Blender-Versionen nicht mehr gibt
# (die Erzeugung wuerde dort mit einer Exception abbrechen -> nur Kommentar)
MODIFIER_SKIP_TYPES = {"SMOKE", "FLUIDSIM", "NURBS_PATH"}

RB_SHAPE_MAP = {0: "BOX", 1: "SPHERE", 2: "CAPSULE", 4: "CONE",
                5: "CONVEX_HULL", 6: "MESH"}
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


def modifier_bpy_type(class_name):
    if class_name in MODIFIER_EXCEPTIONS:
        return MODIFIER_EXCEPTIONS[class_name]
    stem = class_name
    for suf in ("ModifierData", "Modifier"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    return camel_to_bpy(stem)


# ----------------------------------------------------------------------
# Raw-Block-Zugriff (fuer **-Pointerarrays, Textzeilen, Attribute ...)
# ----------------------------------------------------------------------

class Reader:
    def __init__(self, bf):
        self.bf = bf
        self.overrides = {}  # ptr -> (blk, bytes) fuer expandierte Single-Attribute
        self.endian = bf.header.endian.value  # '<' oder '>'
        self.ptr_size = 8 if bf.header.arch.value == "Q" else 4
        self.ptr_fmt = self.endian + ("Q" if self.ptr_size == 8 else "I")
        self.addr_map = {}
        for blk, off in bf.blocks:
            self.addr_map[blk.addr] = (blk, off)
        # Alle Bloecke je Adresse in Dateireihenfolge (fuer v1-Dateien, in
        # denen Adress-IDs pro ID neu vergeben werden und daher mehrfach
        # vorkommen koennen)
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
        """Block zu einer Adresse lesen; bei mehrdeutigen Adressen (v1-Dateien
        vergeben Adress-IDs pro ID-Brospection neu) den ersten Block NACH dem
        Anker (Datei-Offset) nehmen, denn die Datenbloecke einer ID stehen in
        der Datei direkt hinter deren ID-Block. Rueckgabe: (blk, bytes, off)."""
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
# Generische Extraktion
# ----------------------------------------------------------------------

def walk_linked(first, max_items=20000):
    """Geht eine verkettete Liste ueber .next (mit Schutz vor Endlosschleifen)."""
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
    """tinyblend liefert bei count==1 ein Einzelobjekt statt Tupel."""
    if v is None:
        return []
    if isinstance(v, tuple):
        return list(v)
    return [v]


def listbase_items(lb, max_items=20000):
    if lb is None:
        return []
    return walk_linked(safe_get(lb, "first"), max_items)


def simple_scalar(v):
    """Wandelt einen tinyblend-Feldwert in einen einfachen Python-Wert oder None."""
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
        # nur behalten, wenn es wie Text aussieht
        if s and all(32 <= ord(ch) < 127 or ord(ch) > 127 for ch in s):
            # kurze, plausible Strings; lange Padding-Arrays verwerfen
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
    """Alle einfachen (skalaren) Felder eines SDNA-Objekts als dict."""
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
        # komplett leere Strings / Null-Tupel weglassen
        if sv == "" :
            continue
        out[a] = sv
    return out


# ----------------------------------------------------------------------
# Exporter
# ----------------------------------------------------------------------

class _AttrLayer:
    """Pseudo-CustomDataLayer fuer das Attribute-Storage (Blender >= 5.0).

    Stellt die vom Exporter erwarteten Attribute bereit: ``name`` (bytes),
    ``type`` (Legacy-CD-Typcode) und ``ptr_data`` (Adresse der Elementdaten,
    wie bei einem echten CustomDataLayer)."""

    __slots__ = ("name", "type", "ptr_data", "domain", "data_type")

    def __init__(self, name_b, ltype, data_ptr, domain, data_type):
        self.name = name_b
        self.type = ltype
        self.ptr_data = data_ptr
        self.domain = domain
        self.data_type = data_type


def _attr_legacy_type(name, domain, dtype):
    """Bildet einen AttributeStorage-Typcode auf den klassischen
    CustomData-Typcode ab, nach dem der Exporter sucht."""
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
        return 47                      # FLOAT_COLOR (Stride-Check schuetzt)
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
    # x(t) ist (nach Clamping) monoton -> Bisektion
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
    """Worker-Anzahl fuer die parallele Objekt-Extraktion aufloesen.

    Standard: alle CPU-Kerne. Abschaltbar mit BLEND2CODE_JOBS=0/off
    oder explizit gesetzt ueber options["jobs"] / --jobs (CLI)."""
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
    """Mindest-Dateigroesse, ab der parallel extrahiert wird (darunter
    ist der Prozess-Overhead groesser als der Gewinn)."""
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


class BlendExporter:
    def __init__(self, data, filename="datei.blend", options=None):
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
        self.tmp_path = None
        self.version_str = "unbekannt"
        self.objects_info = []
        self.meshes = {}       # name -> info
        self.curves = {}
        self.gp_data = {}
        self.gn_trees = {}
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
        self.world_info = None
        self.total_verts = 0
        self.total_polys = 0
        self._verts_budget_used = 0
        self._mesh_caps = None
        self._truncated = False
        self._reduced = False
        self._auto_target = None

    # -- Warnungen ------------------------------------------------------
    def warn(self, msg):
        if msg not in self.warnings:
            self.warnings.append(msg)

    # -- Oeffnen --------------------------------------------------------
    def open(self):
        data = decompress_blend(self.raw)
        fd, path = tempfile.mkstemp(suffix=".blend")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        self.tmp_path = path
        try:
            self.bf = BlenderFile(path)
        except Exception as e:
            raise BlendExportError(
                f"SDNA-Parser konnte die Datei nicht lesen: {e} "
                f"(Format nach Dekomprimierung: {_magic_hint(data)}; "
                f"erste Bytes: {data[:16]!r}). Die Datei wurde evtl. von "
                "einer neueren Blender-Version gespeichert oder ist "
                "beschaedigt - bitte in Blender oeffnen und erneut "
                "speichern (ggf. unkomprimiert).")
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
        if self.tmp_path and os.path.exists(self.tmp_path):
            try:
                os.unlink(self.tmp_path)
            except Exception:
                pass
        gc.collect()

    def list_struct(self, struct_name):
        try:
            return list(self.bf.list(struct_name))
        except Exception:
            return []

    # -- ID-Properties --------------------------------------------------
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
            # VECTOR / COLOR als float-Array interpretieren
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
                elif typ == 2:  # FLOAT (Bits im int-Feld)
                    raw_i = int_val(safe_get(data_obj, "val"))
                    try:
                        out[name] = struct.unpack(
                            self.reader.endian + "f",
                            struct.pack(self.reader.endian + "i", raw_i))[0]
                    except Exception:
                        out[name] = raw_i
                elif typ in (3, 5):  # ARRAY (5 = aktuell, 3 = Altbestand)
                    out[name] = decode_array(prop)
                elif typ == 10:  # BOOL
                    out[name] = bool(int_val(safe_get(data_obj, "val")))
                elif typ in (7, 9):  # VECTOR / COLOR o.ae.
                    out[name] = decode_array(prop)
                elif typ in (8, 11):  # DOUBLE (val + val2 als 64-Bit)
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

    # -- Mesh-Geometrie -------------------------------------------------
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
            # Einzel-Layer (totlayer == 1) kommt als Einzelobjekt zurueck
            out = [layers]
        elif layers is not None:
            out = listbase_items(layers)
        # Blender >= 5.0: Geometrie-Attribute liegen im Attribute-Storage,
        # manches (z.B. Vertex-Gruppen) weiterhin im CustomData -> vereinen.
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
        # v1-Dateien: Layer-Datenbloecke ueber den Anker (Block-Offset des
        # Meshes) aufloesen und als Override registrieren, damit die Decoder
        # (die nur die Adresse sehen) den richtigen Block einer ID treffen.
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
        """Feld-Offsets einer SDNA-Struktur nach C-Layoutregeln berechnen.

        Rueckgabe: (offsets {feldname: offset}, Struct-Groesse) oder (None, 0).
        Nur fuer flache Strukturen mit skalaren/Pointer-Feldern gedacht
        (Attribute, AttributeArray, AttributeSingle)."""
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
        """Attribute-Eintraege eines AttributeStorage als Rohdaten lesen.

        Rueckgabe: (entries, array_offset); entries sind Tupel
        (name_bytes, data_type, domain, storage_type, data_ptr).
        Das Array wird ueber den Datei-Anker (Block-Offset des Objekts)
        aufgeloest, weil Adress-IDs in v1-Dateien mehrfach vorkommen.
        Nur wenn das scheitert, wird der Parser-Tuple benutzt."""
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
                        except Exception:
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
        """Pseudo-Layer aus dem Attribute-Storage (Blender >= 5.0).

        ``domain`` ist der klassische Mesh-Feldname (vdata/ldata/pdata/...).
        Fuer Meshes wird streng nach der zugehoerigen Attribute-Domain
        gefiltert (0=Punkt, 1=Kante, 2=Face, 3=Ecke); fuer andere Objekte
        (PointCloud & Co.) werden alle Attribute angeboten, die Verbraucher
        filtern selbst nach Namen."""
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
        """Einen AttributeStorage-Eintrag in einen Pseudo-Layer ueberfuehren:
        AttributeArray/AttributeSingle aufloesen, Single-Werte ggf. auf die
        Domain-Anzahl expandieren."""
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
        """Ein Single-Element (1 Wert fuer alle Elemente) auf ``count``
        Elemente expandieren und als Override registrieren."""
        try:
            blk, raw = self.reader.block_bytes(ptr)
            if not raw or len(raw) > 256:
                return
            if len(raw) * count > 268435456:  # 256 MB-Schutz
                return
            self.reader.overrides[ptr] = (blk, raw * count)
        except Exception:
            pass

    def _decode_rgba_layer(self, ptr, count, byte_mode):
        """Farb-Layer dekodieren: float4 (stride>=16) oder byte4 (stride==4)."""
        blk, raw = self.reader.block_bytes(ptr)
        if raw is None or count <= 0:
            return None, None
        stride = len(raw) // count
        if byte_mode:
            if stride != 4:
                return None, None
            # Byte-Farben liegen als sRGB-Bytes vor; die bpy-Setter erwarten
            # Linear-Werte (sie encodieren selbst zurueck zu sRGB-Bytes),
            # daher hier in Linear umrechnen (exakte sRGB-Formel).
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
        """Namen + Gewichte der Vertex-Gruppen (CD_MDEFORMVERT / Legacy)."""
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
        """Shape Keys: Name/spec. Wert + nur die geaenderten Koordinaten."""
        out = []
        key_ptr = ptr_of(mesh, "key")
        if not key_ptr or not verts:
            return out
        key_obj = self.reader.obj_from_addr(key_ptr)
        if key_obj is None:
            return out
        if int_val(safe_get(key_obj, "elemsize")) not in (0, 12):
            return out  # nur Mesh-Keys (float3-Punkte)
        blocks = listbase_items(safe_get(key_obj, "block"))
        if len(blocks) <= 1:
            return out
        for blk in blocks[1:]:  # erster Block ist die Basis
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
                "name": nm, "points": pts,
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
                    continue  # nur BYTE_COLOR / FLOAT_COLOR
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
            "key_action": None, "key_drivers": [],
            "idprops": self.extract_idprops(safe_get(mesh, "id")),
        }
        # Material-Slots (Mesh.mat, **-Pointerarray)
        totcol = int_val(safe_get(mesh, "totcol"))
        mat_ptr = ptr_of(mesh, "mat")
        if mat_ptr and totcol > 0:
            for p in self.reader.decode_ptr_array(mat_ptr, totcol):
                info["materials"].append(self.reader.name_from_ptr(p))
        elif mat_ptr:
            # totcol evtl. 0 obwohl Slots existieren: Blockgroesse schaetzen
            blk, raw = self.reader.block_bytes(mat_ptr)
            if raw:
                n = len(raw) // self.reader.ptr_size
                for p in self.reader.decode_ptr_array(mat_ptr, n):
                    info["materials"].append(self.reader.name_from_ptr(p))
        self.meshes[name] = info

        if not self.options.get("embed_geometry", True):
            return info

        # --- Moderne Attribute (CustomData-Layer) ---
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
            if lname in (".corner_vert", "corner_vert") or (
                    int_val(safe_get(lay, "type")) == 11 and "vert" in lname):
                corners = self._decode_int_layer(ptr, info["totloop"])
            elif int_val(safe_get(lay, "type")) == 49 and not lname.startswith("."):
                uv = self._decode_vec2_layer(ptr, info["totloop"])
                if uv:
                    uv_layers.append((lname, uv))
        for lay in self._cd_layers(mesh, "pdata"):
            lname = cstr(safe_get(lay, "name"))
            ptr = self._layer_data_ptr(lay)
            if lname == "material_index" or (
                    int_val(safe_get(lay, "type")) == 11 and not lname.startswith(".")):
                mat_idx = self._decode_int_layer(ptr, info["totpoly"])
            elif lname == "sharp_face":
                blk, raw = self.reader.block_bytes(ptr)
                if raw is not None:
                    sharp = list(raw[: info["totpoly"]])
        off_ptr = ptr_of(mesh, "poly_offset_indices")
        if off_ptr and info["totpoly"] > 0:
            offsets = self._decode_int_layer(off_ptr, info["totpoly"] + 1, stride=4)

        # --- Legacy (mvert/mloop/mpoly) als Fallback ---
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
                for i in range(info["totpoly"]):
                    o = i * stride
                    ls, tl = struct.unpack_from(self.reader.endian + "ii", raw, o)
                    mi = struct.unpack_from(_mat_fmt, raw, o + _mat_off)[0]
                    offsets.append(ls)
                    mpoly_mat.append(mi)
                last_start = offsets[-1] if offsets else 0
                # totloop des letzten Polys aus MPoly lesen
                if info["totpoly"]:
                    o = (info["totpoly"] - 1) * stride
                    _, tl_last, _ = struct.unpack_from(
                        self.reader.endian + "iii", raw, o)
                    offsets.append(last_start + tl_last)
                if mat_idx is None and any(mpoly_mat):
                    mat_idx = mpoly_mat

        # --- Sehr alte Meshes (vor Blender 2.63): MFace-Quads direkt ---
        mface_polys = None
        if ptr_of(mesh, "mface") and info["totpoly"]:
            blk2, raw2 = self.reader.block_bytes(ptr_of(mesh, "mface"))
            if raw2 and len(raw2) >= info["totpoly"] * 20:
                stride2 = len(raw2) // info["totpoly"]
                mface_polys = []
                mf_mat = []
                for i in range(info["totpoly"]):
                    o = i * stride2
                    vs = struct.unpack_from(self.reader.endian + "iiii", raw2, o)
                    poly = []
                    for v in vs:
                        if not poly or poly[-1] != v:
                            poly.append(v)
                    if len(poly) >= 3:
                        mface_polys.append(poly)
                        mf_mat.append(struct.unpack_from(
                            self.reader.endian + "h", raw2, o + 16)[0])
                if mat_idx is None and any(mf_mat):
                    mat_idx = mf_mat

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
            # Gleichmaessig annehmen: totloop/totpoly pro Face (nur Notfall)
            per = info["totloop"] // max(1, info["totpoly"]) if info["totpoly"] else 0
            if per:
                polys = [list(corners[i * per:(i + 1) * per])
                         for i in range(info["totpoly"])]

        # --- Optional: weld duplicate vertices ---
        if verts and self.options.get("weld"):
            try:
                _before = len(verts)
                verts, polys, mat_idx, sharp, uv_layers = _weld_geometry(
                    verts, polys, mat_idx, sharp, uv_layers)
                if len(verts) < _before:
                    self.warn(f"Mesh '{name}': welded {_before - len(verts)} "
                              f"duplicate vertices.")
            except Exception:
                pass

        # --- Budget / Truncation ---
        max_verts = int(self.options.get("max_verts", 100000000))
        if verts and len(verts) > 0:
            _caps = getattr(self, "_mesh_caps", None)
            if _caps is not None:
                remaining = int(_caps.get(name, len(verts)))
            elif max_verts >= 100000000:
                remaining = len(verts)
            else:
                remaining = max_verts - self._verts_budget_used
            if remaining <= 0:
                self._truncated = True
                self.warn(f"Vertex budget exhausted: mesh '{name}' "
                          f"({len(verts)} verts) was not embedded.")
                verts = None
                polys = None
            elif len(verts) > remaining:
                _orig_n = len(verts)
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
                        uv_layers = [(n, uv[: info["totloop"]]) for n, uv in uv_layers]
                self._verts_budget_used += len(verts)
            else:
                self._verts_budget_used += len(verts)

        info["verts"] = verts
        info["polys"] = polys
        info["uv_layers"] = uv_layers if verts else []
        if mat_idx and any(mat_idx):
            info["material_indices"] = mat_idx
        if sharp is not None:
            info["sharp_face"] = sharp
        # Vertex-Gruppen / Shape Keys / Farb-Attribute nur bei vollstaendiger
        # Geometrie (bei gekuerzter Geometrie passen Indizes nicht mehr)
        if verts and len(verts) == info["totvert"]:
            try:
                _gn, _gw = self._extract_vertex_groups(mesh, info["totvert"])
                info["vertex_groups"] = _gn
                info["vgroup_weights"] = _gw
            except Exception:
                pass
            try:
                info["color_attributes"] = self._extract_mesh_colors(mesh, info)
            except Exception:
                pass
            try:
                info["shape_keys"] = self._extract_shape_keys(mesh, verts)
            except Exception:
                pass
            try:
                _kp = ptr_of(mesh, "key")
                _kobj = self.reader.obj_from_addr(_kp) if _kp else None
                _kadt = safe_get(_kobj, "adt") if _kobj is not None else None
                if _kadt is not None:
                    if ptr_of(_kadt, "action"):
                        _aobj = self.reader.obj_from_addr(ptr_of(_kadt, "action"))
                        info["key_action"] = obj_name(_aobj)
                    if self.options.get("include_animation", True):
                        info["key_drivers"] = self.extract_drivers(_kadt)
            except Exception:
                pass
        if verts:
            self.total_verts += len(verts)
        if polys:
            self.total_polys += len(polys)
        return info

    # -- Kurven ---------------------------------------------------------
    def extract_curve(self, curve):
        name = obj_name(curve) or "Curve"
        if name in self.curves:
            return self.curves[name]
        ctype_int = int_val(safe_get(curve, "type"))
        ctype = OBJ_TYPE_MAP.get(ctype_int, "CURVE")
        info = {
            "name": name, "bpy_type": ctype, "type_int": ctype_int,
            "splines": [], "body": None,
            "props": simple_props(curve, skip=("id", "adt", "ipo", "key")),
            "idprops": self.extract_idprops(safe_get(curve, "id")),
            "materials": [],
        }
        # Material-Slots der Kurve
        totcol = int_val(safe_get(curve, "totcol"))
        if ptr_of(curve, "mat") and totcol > 0:
            for p in self.reader.decode_ptr_array(ptr_of(curve, "mat"), totcol):
                info["materials"].append(self.reader.name_from_ptr(p))
        # Font-Text
        body_ptr = ptr_of(curve, "str")
        if body_ptr:
            b_obj = self.reader.obj_from_addr(body_ptr)
            if isinstance(b_obj, (bytes, bytearray)):
                info["body"] = cstr(bytes(b_obj))
        if info["body"] is None:
            bval = safe_get(curve, "body")
            if isinstance(bval, (bytes, bytearray)):
                info["body"] = cstr(bytes(bval))
        # Splines (Feld heisst 'nurb')
        for sp in listbase_items(safe_get(curve, "nurb")):
            sinfo = {
                "type_int": int_val(safe_get(sp, "type")),
                "orderu": int_val(safe_get(sp, "orderu")),
                "orderv": int_val(safe_get(sp, "orderv")),
                "flagu": int_val(safe_get(sp, "flagu")),
                "flagv": int_val(safe_get(sp, "flagv")),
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

    # -- Node-Trees (Material / World) ----------------------------------
    def _socket_default(self, sock):
        stype = int_val(safe_get(sock, "type"))
        resolved = None
        field_used = None
        for fname in ("default_value", "socket_data", "storage"):
            if ptr_of(sock, fname):
                resolved = safe_get(sock, fname)
                field_used = fname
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
        # Objekt (ValueFloat / ValueVector / ...)
        v = safe_get(resolved, "value")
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
            if stype == 5:
                return int(v)
            return float(v) if stype == 0 else v
        return simple_scalar(v)

    def extract_grease_pencil(self, gp):
        """Grease-Pencil-Daten lesen: v3 (Blender >= 5.0, CurvesGeometry
        in Drawings) und v2 (bGPdata mit Layer/Frame/Stroke-Listen)."""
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
                        # values ist ein Array von GreasePencilFrame-Structs
                        # (drawing_index = erstes int-Feld), keine Pointer.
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
                # Root-Gruppe selbst erzeugt keinen Layer-Eintrag (nur
                # Kinder); falls Root ein Layer waere, faellt er durch.
            if not info["layers"] and info["drawings"]:
                info["layers"] = [{"name": "Layer",
                                   "frames": [(1, 0)]}]
        else:
            # ---- v2 (Legacy) ----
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

    def _collect_gn_trees(self):
        """Geometry-Nodes-Gruppen sammeln, die von Modifiern referenziert
        werden (NodeTree in Blender <= 4.x, bNodeTree in >= 5.0)."""
        self.gn_trees = {}
        _names = []
        for _info in getattr(self, "objects_info", []):
            for _mod in _info.get("modifiers", []):
                _ng = (_mod.get("refs") or {}).get("node_group")
                if _ng and _ng not in _names:
                    _names.append(_ng)
        if not _names:
            return
        _blocks = {}
        for _cls in ("bNodeTree", "NodeTree"):
            for _nt in self.list_struct(_cls):
                _nm = obj_name(_nt)
                if _nm in _names and _nm not in _blocks:
                    _blocks[_nm] = _nt
        # Auch verschachtelte Gruppen (Group-Nodes in GN-Trees) einsammeln
        _queue = [_blocks[_nm] for _nm in _names if _nm in _blocks]
        _seen = set(_names)
        for _nt in list(_queue):
            try:
                _tr = self.extract_nodetree(_nt)
            except Exception:
                continue
            for _nd in _tr.get("nodes", []):
                _sub = (_nd.get("storage_refs") or {}).get("node_tree")
                if _sub and _sub not in _seen:
                    _seen.add(_sub)
                    for _cls in ("bNodeTree", "NodeTree"):
                        for _cand in self.list_struct(_cls):
                            if obj_name(_cand) == _sub:
                                _blocks[_sub] = _cand
                                _queue.append(_cand)
                                break
        for _nm, _nt in _blocks.items():
            try:
                self.gn_trees[_nm] = self.extract_nodetree(_nt)
            except Exception:
                continue

    def extract_nodetree(self, tree):
        result = {"nodes": [], "links": []}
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
                "location": safe_get(node, "location") or (0, 0),
                "inputs": [],
                "storage_props": {},
                "storage_refs": {},
            }
            # Eingaben mit Default-Werten
            for sock in listbase_items(safe_get(node, "inputs")):
                dv = self._socket_default(sock)
                ninfo["inputs"].append({
                    "name": cstr(safe_get(sock, "name")),
                    "type": int_val(safe_get(sock, "type")),
                    "default": dv,
                })
            # Storage-Struktur (z.B. Noise-Einstellungen, ColorBand)
            storage = safe_get(node, "storage")
            if storage is not None and not isinstance(storage, (bytes, bytearray, int, float)):
                ninfo["storage_props"] = simple_props(storage)
                # Referenzen auf Datenbloecke im Storage (z.B. Image im TexImage-Node)
                for a in dir(storage):
                    if a.startswith("_") or a.startswith("ptr_"):
                        continue
                    if a in ("file", "tree", "CACHE", "CLASSES", "FMT", "VERSION"):
                        continue
                    try:
                        v = getattr(storage, a)
                    except Exception:
                        continue
                    if v is not None and not isinstance(v, (int, float, bytes, tuple, str)):
                        nm = obj_name(v)
                        if nm:
                            ninfo["storage_refs"][a] = nm
                # Blender 5.x: ID-Referenz des Nodes selbst (bNode.id)
                # traegt z.B. das Image beim TexImage-Node (das *image-Feld
                # wurde aus NodeTexImage entfernt).
                _idref = safe_get(node, "id")
                _idnm = obj_name(_idref) if _idref is not None else None
                if _idnm:
                    _tn = None
                    try:
                        _addr = ptr_of(node, "id")
                        for _h, _o in self.bf.blocks:
                            if _h.addr == _addr:
                                _tn = self.bf.index.type_names[
                                    self.bf.index.structures[_h.sdna][0]]
                                break
                    except Exception:
                        _tn = None
                    if _tn == "Image":
                        ninfo["storage_refs"].setdefault("image", _idnm)
                    elif _tn == "Material":
                        ninfo["storage_refs"]["material"] = _idnm
                    elif _tn in ("NodeTree", "bNodeTree"):
                        ninfo["storage_refs"]["node_tree"] = _idnm
                    elif _tn == "Object":
                        ninfo["storage_refs"].setdefault("object", _idnm)
                # ColorBand-Elemente (Color Ramp)
                if ninfo["idname"] == "ShaderNodeValToRGB":
                    elems = self._colorband_elements(storage)
                    if elems:
                        ninfo["ramp_elements"] = elems
                        cb_props = simple_props(storage)
                        for k in ("tot", "colormode", "color_mode"):
                            if k in cb_props:
                                ninfo["storage_props"][k] = cb_props[k]
            _orig_idn = ninfo["idname"]
            if _orig_idn in ("ShaderNodeMaterial", "ShaderNodeInputMaterial"):
                ninfo["skip"] = True
            elif _orig_idn in _NODE_TYPE_RENAMES:
                ninfo["idname"] = _NODE_TYPE_RENAMES[_orig_idn]
                _iren = _NODE_INPUT_RENAMES.get(_orig_idn) or {}
                if _iren:
                    for _inp in ninfo["inputs"]:
                        if _inp["name"] in _iren:
                            _inp["name"] = _iren[_inp["name"]]
            result["nodes"].append(ninfo)
        for link in listbase_items(safe_get(tree, "links")):
            try:
                fn = safe_get(link, "fromnode")
                tn = safe_get(link, "tonode")
                fs = safe_get(link, "fromsock")
                ts = safe_get(link, "tosock")
                result["links"].append((
                    cstr(safe_get(fn, "name")), cstr(safe_get(fs, "name")),
                    cstr(safe_get(tn, "name")), cstr(safe_get(ts, "name")),
                ))
            except Exception:
                continue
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
                                "socket_type": cstr(_st),
                                "flag": int_val(safe_get(_it, "flag"), 1),
                            })
                        else:
                            _walk_panel(_it, _depth + 1)
                _walk_panel(safe_get(_ti, "root_panel"))
        except Exception:
            pass
        result["interface"] = _iface
        return result

    def _colorband_elements(self, storage):
        elems = []
        data = safe_get(storage, "data")
        tot = int_val(safe_get(storage, "tot"))
        # data kann ein Pointer-Array auf CBData-Strukturen sein
        ptr = ptr_of(storage, "data")
        items = []
        if isinstance(data, tuple):
            items = list(data)
        elif ptr and tot > 0:
            for p in self.reader.decode_ptr_array(ptr, tot):
                o = self.reader.obj_from_addr(p)
                if o is not None:
                    items.append(o)
        for el in items:
            pos = safe_get(el, "pos")
            col = safe_get(el, "col")
            if pos is None:
                pos = safe_get(el, "position")
            if isinstance(pos, (int, float)) and col is not None:
                elems.append((float(pos), tuple(float(c) for c in col)
                              if isinstance(col, tuple) else col))
        return elems

    def extract_material(self, mat):
        name = obj_name(mat) or "Material"
        if name in self.materials:
            return self.materials[name]
        diffuse = safe_get(mat, "diffuse_color")
        info = {
            "name": name,
            "diffuse_color": tuple(diffuse) if isinstance(diffuse, tuple) else None,
            "use_nodes": bool(int_val(safe_get(mat, "use_nodes"), 0)) if safe_get(mat, "use_nodes") is not None else None,
            "nodetree": {"nodes": [], "links": []},
            "idprops": self.extract_idprops(safe_get(mat, "id")),
            "props": {},
        }
        if self.options.get("include_nodes", True):
            info["nodetree"] = self.extract_nodetree(safe_get(mat, "nodetree"))
        self.materials[name] = info
        return info

    # -- Einfache Datenbloecke ------------------------------------------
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
            "energy": safe_get(lamp, "energy"),
            "color": _rgb,
            "props": simple_props(lamp, skip=("id", "adt", "preview", "nodes")),
            "idprops": self.extract_idprops(safe_get(lamp, "id")),
        }
        self.lamps[name] = info
        return info

    def extract_camera(self, cam):
        name = obj_name(cam) or "Camera"
        if name in self.cameras:
            return self.cameras[name]
        info = {
            "name": name,
            "props": simple_props(cam, skip=("id", "adt", "dof", "pano")),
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
            # bonebase enthaelt nur Top-Level-Bones; Kinder liegen in childbase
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
        gx, gy = safe_get(img, "gen_x"), safe_get(img, "gen_y")
        if isinstance(gx, int) and gx and isinstance(gy, int) and gy:
            imgsize = (gx, int_val(gy))
        elif isinstance(size, tuple) and len(size) >= 2 and size[0]:
            imgsize = tuple(size[:2])
        else:
            imgsize = None
        info = {
            "name": name,
            "filepath": cstr(safe_get(img, "filepath")),
            "size": imgsize,
            "source": int_val(safe_get(img, "source")),
            "alpha_mode": int_val(safe_get(img, "alpha_mode")) if safe_get(img, "alpha_mode") is not None else None,
        }
        try:
            _pf_ptr = ptr_of(img, "packedfile")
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
        except Exception:
            pass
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
            # Positionen aus Layer 'position' (PointCloud: pdata, Mesh-artig: vdata)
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
            except Exception:
                pass
        self.simple_data[key] = info
        return info

    # -- Animation / Driver ---------------------------------------------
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
                self.warn(f"Slotted-Action '{name}' konnte nicht gelesen werden: {e}")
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
                    fc_ptrs = self.reader.decode_ptr_array(
                        ptr_of(bag, "fcurve_array"),
                        int_val(safe_get(bag, "fcurve_array_num")))
                    for fp in fc_ptrs:
                        fc = self.reader.obj_from_addr(fp)
                        if fc is not None:
                            out.append(self.extract_fcurve(fc))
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
                        "idtype_int": int_val(safe_get(t, "idtype")),
                        "data_path": dpath,
                        "pchan_name": cstr(safe_get(t, "pchan_name")),
                        "transChan": int_val(safe_get(t, "transChan")),
                    })
                variables.append({
                    "name": cstr(safe_get(var, "name")),
                    "type_int": int_val(safe_get(var, "type")),
                    "targets": targets,
                })
            drivers.append({
                "rna_path": cstr(safe_get(fc, "rna_path")),
                "array_index": int_val(safe_get(fc, "array_index")),
                "type_int": int_val(safe_get(drv, "type"), 1),
                "expression": cstr(safe_get(drv, "expression")),
                "variables": variables,
            })
        return drivers

    # -- Modifier / Constraints ------------------------------------------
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
            # Zeiger-Ziele (Boolean-Objekt, Mirror-Objekt, Array-Objekt ...)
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
            mods.append({
                "name": mname, "class": cls,
                "bpy_type": modifier_bpy_type(cls),
                "type_int": int_val(safe_get(base, "type")),
                "props": props, "refs": refs, "settings": _settings,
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
            axes = {}
            if data_obj is not None:
                if cls == "bTrackToConstraint":
                    # Blender >= 4.0: Achsen in reserved1/reserved2
                    _r1 = int_val(safe_get(data_obj, "reserved1"))
                    _r2 = int_val(safe_get(data_obj, "reserved2"))
                    _fl = int_val(safe_get(data_obj, "flags"))
                    _track = _r1 if 0 <= _r1 <= 5 else None
                    _up = _r2 if 0 <= _r2 <= 2 else None
                    if (_track is None or _up is None) and _fl:
                        if _track is None and 0 <= (_fl & 7) <= 5:
                            _track = _fl & 7
                        if _up is None and 0 <= ((_fl >> 3) & 3) <= 2:
                            _up = (_fl >> 3) & 3
                    axes = {"track_axis": _track, "up_axis": _up}
                elif cls == "bDampTrackConstraint":
                    _tf = int_val(safe_get(data_obj, "trackflag"))
                    axes = {"track_axis": _tf if 0 <= _tf <= 5 else None}
                elif cls == "bLockTrackConstraint":
                    _tf = int_val(safe_get(data_obj, "trackflag"))
                    _lf = int_val(safe_get(data_obj, "lockflag"))
                    axes = {"track_axis": _tf if 0 <= _tf <= 5 else None,
                            "lock_axis": _lf if 0 <= _lf <= 2 else None}
            cons.append({
                "name": cstr(safe_get(con, "name")),
                "class": cls,
                "bpy_type": CONSTRAINT_TYPE_MAP.get(cls),
                "type_int": int_val(safe_get(con, "type")),
                "enforce": safe_get(con, "enforce"),
                "props": props, "refs": refs, "axes": axes,
            })
        return cons

    # -- Objekte ----------------------------------------------------------
    def _mp_budget_ok(self):
        # Parallele Extraktion ist nur sicher, wenn das Vertex-Budget
        # nicht von der Reihenfolge abhaengt: entweder existieren
        # feste Pro-Mesh-Caps, oder das Budget wird ueberhaupt nicht
        # erreicht (kein Abschneiden moeglich).
        if getattr(self, "_mesh_caps", None) is not None:
            return True
        _cap = int(self.options.get("max_verts", 100000000) or 100000000)
        if _cap >= 100000000:
            return True
        _tot = 0
        for _m in self.list_struct("Mesh"):
            _tot += int_val(safe_get(_m, "totvert"))
        return _tot <= _cap

    def _extract_objects_parallel(self, objs, jobs, progress_cb=None):
        # Objekt-Extraktion auf mehrere Prozesse verteilen. Jede
        # Objekt-Extraktion ist unabhaengig (gemeinsame Datenbloecke
        # werden per Name dedupliziert); die Ergebnisse werden in
        # Original-Reihenfolge zusammengefuert, sodass das Ergebnis
        # identisch zur seriellen Extraktion ist. Jeder Fehler faellt
        # auf den seriellen Pfad zurueck (Aufrufer behandelt das).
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
                _fh.write(self.raw)
            _ctx_name = os.environ.get("BLEND2CODE_MP_CONTEXT", "")
            if _ctx_name in ("spawn", "fork", "forkserver"):
                _ctx = _mp.get_context(_ctx_name)
            else:
                _ctx = _mp.get_context("spawn" if os.name == "nt" else "fork")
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
                    if progress_cb is not None:
                        try:
                            progress_cb(15 + int(35 * _done / max(1, len(_tasks))),
                                        "Reading objects (parallel)")
                        except Exception:
                            pass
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
                    self.warn(f"Objekt konnte nicht gelesen werden: {_pl['error']}")
            self.total_verts = sum(len(_m.get("verts") or [])
                                   for _m in self.meshes.values())
            self.total_polys = sum(len(_m.get("polys") or [])
                                   for _m in self.meshes.values())
        finally:
            try:
                os.unlink(_path)
            except Exception:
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
            "empty_drawtype": int_val(safe_get(obj, "empty_drawtype")),
            "empty_image": None,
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
        # Material-Slots auf Objekt-Ebene
        totcol_o = int_val(safe_get(obj, "totcol"))
        if ptr_of(obj, "mat") and totcol_o > 0:
            for p in self.reader.decode_ptr_array(ptr_of(obj, "mat"), totcol_o):
                info["materials_obj"].append(self.reader.name_from_ptr(p))
        # AnimData: Action + Driver
        adt = safe_get(obj, "adt")
        if adt is not None:
            if ptr_of(adt, "action"):
                act_obj = self.reader.obj_from_addr(ptr_of(adt, "action"))
                info["action_name"] = obj_name(act_obj)
            if self.options.get("include_animation", True):
                info["drivers"] = self.extract_drivers(adt)
        if self.options.get("include_animation", True):
            info["modifiers"] = self.extract_modifiers(obj)
            info["constraints"] = self.extract_constraints(obj)
        else:
            # Modifier sind keine Animation - trotzdem immer behalten:
            info["modifiers"] = self.extract_modifiers(obj)
            info["constraints"] = self.extract_constraints(obj)

        # Datenblock registrieren / extrahieren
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
                self.warn(f"Datenblock '{data_name}' ({data_cls}) konnte nicht "
                          f"vollstaendig gelesen werden: {e}")
        # Rigid-Body-Physik des Objekts
        _rbo = safe_get(obj, "rigidbody_object")
        if _rbo is not None:
            try:
                info["rigid"] = simple_props(_rbo) or None
            except Exception:
                info["rigid"] = None
        # Statische Pose: Knochen-Transforms, Custom-Props, Knochen-Constraints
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
            except Exception:
                pass
        # Vertex-Gruppen pro Objekt (Legacy < 4.0: Object.defbase;
        # neuere Dateien speichern sie im Mesh -> dort gelesen)
        if data_cls == "Mesh" and data_obj is not None:
            try:
                _db = safe_get(obj, "defbase")
                if _db is not None and safe_get(data_obj, "vertex_group_names") is None:
                    info["vgroup_names"] = [cstr(safe_get(vg, "name"))
                                            for vg in listbase_items(_db)]
            except Exception:
                pass
        self.objects_info.append(info)
        return info

    # -- Sammlungen / Szenen ----------------------------------------------
    def extract_collections(self):
        # Master-Collection(s) der Szenen bestimmen (nicht als eigene Collection erzeugen)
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
                # Neu: CollectionChild-Wrapper mit .collection; alt: Collection direkt
                tgt = safe_get(ch, "collection") or ch
                nm = obj_name(tgt)
                if nm and nm not in masters:
                    child_names.append(nm)
            self.collections[name] = {
                "name": name, "objects": obj_names, "children": child_names,
            }
        # Mitgliedschaft auf Objekte zurueckrechnen
        for cname, cinfo in self.collections.items():
            for oname in cinfo["objects"]:
                for oi in self.objects_info:
                    if oi["name"] == oname and cname not in oi["collections"]:
                        oi["collections"].append(cname)

    def extract_scenes(self):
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
                    except Exception:
                        pass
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
                "props": simple_props(r, skip=("imformat", "preview", "dither_intensity")) if r else {},
            })
        # Welt
        for w in self.list_struct("World"):
            wname = obj_name(w) or "World"
            winfo = {"name": wname, "nodetree": {"nodes": [], "links": []}}
            if self.options.get("include_nodes", True):
                winfo["nodetree"] = self.extract_nodetree(safe_get(w, "nodetree"))
            else:
                winfo["nodetree"] = self.extract_nodetree(safe_get(w, "nodetree"))
            self.world_info = winfo

    # -- Gesamt-Extraktion --------------------------------------------------
    def extract_all(self):
        self.open()
        try:
            _cb = getattr(self, "_progress_cb", None)
            if _cb is not None:
                try:
                    _cb(12, "Parsing file structure")
                except Exception:
                    pass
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
                    if _given >= 1000:
                        _cap = min(_cap, _given)
                    if _tot > _cap and _cap > 0:
                        # Proportional per-mesh shares instead of one global
                        # budget that starves later meshes (empty shells).
                        # Mode 'Alles' has a huge cap and never lands here.
                        self._mesh_caps = {}
                        _nmesh = sum(1 for _x in _mesh_verts if _x[1] > 0) or 1
                        _min_share = max(1, min(24, _cap // _nmesh // 2))
                        for _mn, _mv in _mesh_verts:
                            if _mv <= 0:
                                continue
                            _share = int(_cap * _mv / _tot)
                            _share = max(_share, min(_mv, _min_share))
                            self._mesh_caps[_mn] = min(_share, _mv)
                        _csum = sum(self._mesh_caps.values())
                        if _csum > _cap:
                            _f = float(_cap) / float(_csum)
                            for _mn in self._mesh_caps:
                                self._mesh_caps[_mn] = max(1, int(self._mesh_caps[_mn] * _f))
                        self._auto_target = _cap
                        self.warn(f"Vertex budget {_cap}: scene declares {_tot} "
                                  f"vertices - meshes are proportionally reduced "
                                  f"to fit (mode 'Alles' keeps full geometry).")
                except Exception:
                    pass
            # Datenbloecke zuerst katalogisieren (fuer Referenzen)
            for mat in self.list_struct("Material"):
                try:
                    self.extract_material(mat)
                except Exception as e:
                    self.warn(f"Material konnte nicht gelesen werden: {e}")
            for img in self.list_struct("Image"):
                try:
                    self.extract_image(img)
                except Exception:
                    pass
            for txt in self.list_struct("Text"):
                try:
                    self.extract_text(txt)
                except Exception as e:
                    self.warn(f"Textblock konnte nicht gelesen werden: {e}")
            for act in self.list_struct("bAction"):
                try:
                    self.extract_action(act)
                except Exception as e:
                    self.warn(f"Action konnte nicht gelesen werden: {e}")
            _objs = self.list_struct("Object")
            _parallel_done = False
            _jobs = _mp_resolve_jobs(self.options)
            if _jobs > 1 and len(_objs) >= 4 and len(self.raw) >= _mp_min_bytes():
                _jobs = min(_jobs, len(_objs))
                # Sehr grosse Dateien: Worker-Zahl begrenzen, damit der
                # Speicherverbrauch (Dateikopie je Prozess) im Rahmen bleibt.
                if len(self.raw) > 512000000:
                    _jobs = min(_jobs, 4)
                elif len(self.raw) > 128000000:
                    _jobs = min(_jobs, 8)
                if _jobs > 1 and self._mp_budget_ok():
                    try:
                        self._extract_objects_parallel(_objs, _jobs, _cb)
                        _parallel_done = True
                    except Exception as _mpe:
                        self.warn(f"Parallele Extraktion fehlgeschlagen ({_mpe}) - serielle Extraktion wird verwendet.")
            if not _parallel_done:
                for _oi, o in enumerate(_objs):
                    if _cb is not None and _objs:
                        try:
                            _cb(15 + int(35 * _oi / len(_objs)), "Reading objects")
                        except Exception:
                            pass
                    try:
                        self.extract_object(o)
                    except Exception as e:
                        self.warn(f"Objekt konnte nicht gelesen werden: {e}")
            # Uebrige Datenbloecke, die evtl. nicht an Objekten haengen
            for lamp in self.list_struct("Lamp"):
                self.extract_lamp(lamp)
            for cam in self.list_struct("Camera"):
                self.extract_camera(cam)
            for arm_name in ("bArmature", "Armature"):
                for arm in self.list_struct(arm_name):
                    self.extract_armature(arm)
            try:
                self.extract_collections()
            except Exception as e:
                self.warn(f"Collections konnten nicht gelesen werden: {e}")
            try:
                self.extract_scenes()
            except Exception as e:
                self.warn(f"Szene konnte nicht gelesen werden: {e}")
            try:
                self._collect_gn_trees()
            except Exception as e:
                self.warn(f"Geometry Nodes konnten nicht gelesen werden: {e}")
        finally:
            self.close()

    # =====================================================================
    # CODE-GENERIERUNG (nur Code!)
    # =====================================================================

    def generate_code(self):
        _gcb = getattr(self, "_progress_cb", None)
        if _gcb is not None:
            try:
                _gcb(53, "Generating code")
            except Exception:
                pass
        _drop_comments = bool(self.options.get("kompakt")) or not self.options.get("comments", True)

        class _CodeLines(list):
            """Listen-Unterklasse: ohne Kommentare (Option "comments" aus
            oder Kompakt-Modus) fallen Kommentarzeilen komplett weg -
            die erzeugte Datei enthaelt dann nur Code."""
            def append(self, s):
                if _drop_comments and s.lstrip().startswith("#"):
                    return
                super().append(s)

        L = _CodeLines()
        ap = L.append
        self._prims = {}
        if self.options.get("rekonstruktiv"):
            for _nm, _inf in self.meshes.items():
                _det = self._detect_primitive(_inf)
                if _det:
                    self._prims[_nm] = _det
            if self._prims and not getattr(self, "_prim_warned", False):
                self._prim_warned = True
                self.warnings.append(
                    "Rekonstruktiv-Modus: %d von %d Mesh(es) als exakte "
                    "Blender-Primitiven erkannt (kuerzerer Code)."
                    % (len(self._prims), len(self.meshes)))

        ap("# ============================================================")
        ap("# BLENDER -> CODE  (von blend_to_code erzeugt)")
        ap("# Compatibility : core geometry runs on Blender 2.80+; tested on 4.5 and 5.3")
        ap(f"# Quelldatei : {self.filename}")
        ap(f"# Blender-Datei-Version: {self.version_str}")
        ap(f"# Objekte: {len(self.objects_info)} | Meshes: {len(self.meshes)} | "
           f"Materialien: {len(self.materials)} | Aktionen: {len(self.actions)} | "
           f"Textbloecke: {len(self.texts)}")
        ap(f"# Vertices gesamt: {self.total_verts} | Polygone: {self.total_polys}")
        if self._truncated:
            ap("# HINWEIS: Geometrie wurde wegen des Groessen-Limits gekuerzt")
            ap("# (siehe TRUNCATED-Kommentare bei den betroffenen Meshes).")
        if getattr(self, "_prims", None):
            ap(f"# Rekonstruktiv-Modus: {len(self._prims)} Primitiv(e) erkannt")
        ap("# Ausfuehren: In Blender im Scripting-Tab einfuegen und Run druecken,")
        ap("# oder: blender --background --python diese_datei.py")
        ap("# Hinweis: Node-/Modifier-Einstellungen, die unten als Kommentar")
        ap("# stehen, sind Rohwerte aus der .blend - die KI kann sie bei Bedarf")
        ap("# in passende bpy-API uebersetzen.")
        ap("# ============================================================")
        ap("import bpy")
        ap("import math")
        if self.options.get("kompakt"):
            ap("import zlib as _zlib")
            ap("import base64 as _b64")
        ap("")
        ap("# --- Szene leeren ---")
        ap("bpy.ops.wm.read_factory_settings(use_empty=True)")
        ap("")

        self._gen_images(L)
        self._gen_materials(L)
        self._gen_meshes(L)
        self._gen_curves(L)
        self._gen_lamps_cameras(L)
        self._gen_simple_data(L)
        self._gen_armatures_data(L)
        self._gen_collections_create(L)
        self._gen_gn_trees(L)
        self._gen_grease_pencils(L)
        self._gen_objects(L)
        self._gen_armature_bones(L)
        self._gen_modifiers_constraints(L)
        self._gen_rigid_bodies(L)
        self._gen_animation(L)
        if self.options.get("include_texts", True):
            self._gen_texts(L)
        self._gen_scene_world(L)
        if self.options.get("save_blend"):
            _stem = self.filename or "reconstructed"
            if _stem.lower().endswith(".blend"):
                _stem = _stem[:-6]
            _stem = _stem.replace("/", "_").replace("\\", "_") or "reconstructed"
            _out_name = _stem + ".blend"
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
        ap("# Ende. Alle Objekte wurden erzeugt.")
        return "\n".join(L) + "\n"

    # -- Bilder -----------------------------------------------------------
    def _gen_images(self, L):
        if not self.images:
            return
        ap = L.append
        ap("# --- Bilder ---")
        _suffixes = [(b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"),
                     (b"GIF8", ".gif"), (b"BM", ".bmp"),
                     (b"\x76\x2f\x31\x01", ".exr"), (b"#?", ".hdr")]
        for ii, info in enumerate(self.images.values()):
            _packed = info.get("packed") if self.options.get("embed_images", True) else None
            if _packed and len(_packed) <= 64 * 1024 * 1024:
                import base64 as _b64mod
                _suf = ".png"
                for _magic, _s in _suffixes:
                    if _packed[:len(_magic)] == _magic:
                        _suf = _s
                        break
                _b64 = _b64mod.b64encode(_packed).decode("ascii")
                _w, _h = (info["size"] or (64, 64))[0], (info["size"] or (64, 64))[1]
                ap(f"# Image '{info['name']}': gepackte Bilddaten eingebettet "
                   f"({len(_packed)} Bytes)")
                ap("import base64 as _b64, os as _os, tempfile as _tf")
                ap(f"_fd, _pp = _tf.mkstemp(suffix={_suf!r})")
                ap(f"_img{ii} = None")
                ap("try:")
                ap("    with _os.fdopen(_fd, 'wb') as _fh:")
                ap("        _fh.write(_b64.b64decode(")
                for _s0 in range(0, len(_b64), 100):
                    ap(f"            {_b64[_s0:_s0 + 100]!r}")
                ap("        ))")
                ap("except Exception:")
                ap("    pass")
                ap("try:")
                ap(f"    _img{ii} = bpy.data.images.load(_pp, check_existing=False)")
                ap(f"    _img{ii}.name = {info['name']!r}")
                ap(f"    _img{ii}.pack()")
                ap("except Exception:")
                ap(f"    _img{ii} = bpy.data.images.new({info['name']!r}, {_w}, {_h})")
                ap("try:")
                ap("    _os.unlink(_pp)")
                ap("except Exception:")
                ap("    pass")
                ap(f"del _img{ii}")
                ap("")
                continue
            if _packed:
                ap(f"# Image '{info['name']}': Bilddaten zu gross zum Einbetten "
                   f"({len(_packed) // (1024 * 1024)} MB) - nur Verweis/Platzhalter")
            ap(f"# Image '{info['name']}' Groesse: {info['size']} "
               f"Quelle(int): {info['source']}")
            if info["filepath"]:
                ap("try:")
                ap(f"    bpy.data.images.load({info['filepath']!r}, check_existing=True)")
                ap("except Exception:")
                ap(f"    bpy.data.images.new({info['name']!r}, "
                   f"{(info['size'] or (64, 64))[0]}, {(info['size'] or (64, 64))[1]})"
                   f"  # Originalbild am Pfad nicht gefunden - Platzhalter")
            else:
                ap(f"bpy.data.images.new({info['name']!r}, "
                   f"{(info['size'] or (64, 64))[0]}, {(info['size'] or (64, 64))[1]})")
            ap("")

    # -- Materialien / Nodes ----------------------------------------------
    def _gen_materials(self, L):
        if not self.materials:
            return
        ap = L.append
        ap("# --- Materialien ---")
        for mi, (name, info) in enumerate(self.materials.items()):
            mv = f"mat_{mi}"
            ap(f"{mv} = bpy.data.materials.new(name={name!r})")
            if info.get("diffuse_color"):
                ap(f"{mv}.diffuse_color = {vec_repr(info['diffuse_color'], 4)}")
            nodes = info["nodetree"].get("nodes", [])
            if nodes:
                self._gen_node_tree(L, info["nodetree"], mv, f"m{mi}")
            if info.get("idprops"):
                ap(f"# Custom Properties von Material '{name}': "
                   f"{_dict_comment(info['idprops'])}")
            ap("")

    def _gen_node_tree(self, L, tree, owner_var, prefix, create_lines=None):
        ap = L.append
        ntv = f"nt_{prefix}"
        if create_lines:
            for _cl in create_lines:
                ap(_cl)
        else:
            ap(f"{owner_var}.use_nodes = True")
            ap(f"{ntv} = {owner_var}.node_tree")
            ap(f"for _n in list({ntv}.nodes): {ntv}.nodes.remove(_n)")
        node_vars = {}
        for ni, node in enumerate(tree.get("nodes", [])):
            nv = f"node_{prefix}_{ni}"
            if node.get("skip"):
                continue
            node_vars[node["name"]] = nv
            idname = node["idname"] or "ShaderNodeBsdfPrincipled"
            ap(f"{nv} = {ntv}.nodes.new(type={idname!r})")
            if node["name"]:
                ap(f"{nv}.name = {node['name']!r}")
            loc = node.get("location") or (0, 0)
            try:
                ap(f"{nv}.location = ({fnum(loc[0])}, {fnum(loc[1])})")
            except Exception:
                pass
            # Storage-Referenz: Bild im Image-Node zuweisen
            for field, imgname in (node.get("storage_refs") or {}).items():
                if field == "image":
                    ap(f"if {imgname!r} in bpy.data.images: "
                       f"{nv}.image = bpy.data.images[{imgname!r}]")
                elif field == "material":
                    ap(f"if 'Material' in {nv}.inputs and {imgname!r} in bpy.data.materials:")
                    ap(f"    {nv}.inputs['Material'].default_value = bpy.data.materials[{imgname!r}]")
                elif field == "node_tree":
                    ap(f"if hasattr({nv}, 'node_tree') and {imgname!r} in bpy.data.node_groups:")
                    ap(f"    {nv}.node_tree = bpy.data.node_groups[{imgname!r}]")
            # Color-Ramp-Elemente
            if node.get("ramp_elements"):
                ap(f"# ColorRamp-Elemente von '{node['name']}':")
                for ei, (pos, col) in enumerate(node["ramp_elements"]):
                    if ei == 0:
                        ap(f"{nv}.color_ramp.elements[0].position = {fnum(pos)}")
                        ap(f"{nv}.color_ramp.elements[0].color = {vec_repr(col, 4)}")
                    elif ei == 1:
                        ap(f"if len({nv}.color_ramp.elements) > 1:")
                        ap(f"    {nv}.color_ramp.elements[1].position = {fnum(pos)}")
                        ap(f"    {nv}.color_ramp.elements[1].color = {vec_repr(col, 4)}")
                    else:
                        ap(f"_el = {nv}.color_ramp.elements.new({fnum(pos)})")
                        ap(f"_el.color = {vec_repr(col, 4)}")
            # Eingabe-Defaults
            for inp in node.get("inputs", []):
                dv = inp.get("default")
                if dv is None or not inp["name"]:
                    continue
                if isinstance(dv, tuple):
                    dv_s = vec_repr(dv)
                elif isinstance(dv, bool):
                    dv_s = repr(dv)
                elif isinstance(dv, int):
                    dv_s = repr(dv)
                elif isinstance(dv, float):
                    dv_s = fnum(dv)
                else:
                    continue
                ap(f"if {inp['name']!r} in {nv}.inputs: "
                   f"{nv}.inputs[{inp['name']!r}].default_value = {dv_s}")
            if node.get("storage_props"):
                ap(f"# Storage von {idname} '{node['name']}': "
                   f"{_dict_comment(node['storage_props'])}")
        for (fn, fs, tn, ts) in tree.get("links", []):
            if fn in node_vars and tn in node_vars:
                ap(f"if {fs!r} in {node_vars[fn]}.outputs and {ts!r} in {node_vars[tn]}.inputs:")
                ap(f"    {ntv}.links.new({node_vars[fn]}.outputs[{fs!r}], "
                   f"{node_vars[tn]}.inputs[{ts!r}])")
        ap("")

    # -- Primitiv-Erkennung fuer den Rekonstruktiv-Modus -------------------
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
        # Blender teilt linear und normalisiert erst am Ende auf den Radius
        gen = []
        for (x, y, z) in verts:
            ln = _m.sqrt(x * x + y * y + z * z) or 1.0
            s = radius / ln
            gen.append((x * s, y * s, z * s))
        return gen, [list(f) for f in faces]

    def _detect_primitive(self, info):
        # Erkennt exakte Blender-Primitiven (Wuerfel, Kugel, Zylinder,
        # Kegel, Torus, Ebene, Kreis). Liefert (opsname, parameter, label)
        # oder None. Verifiziert wird streng: die generierte Vertex- und
        # Polygonmenge muss exakt (4 Dezimalen) mit der Datei matchen -
        # sonst faellt das Mesh auf die exakten Vertexlisten zurueck.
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
            # Toleranz-Fallback gegen Rundungsgrenzen an der 4. Dezimale:
            # jeder generierte Vertex wird seinem naechsten echten Vertex
            # zugeordnet (Zellen-Raster-Suche, Toleranz 2.5e-4).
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

        # ---- Wuerfel ------------------------------------------------------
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

        # ---- Ebene ---------------------------------------------------------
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

        # ---- Kreis (alle Vertices in einer Ebene z~0) ---------------------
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

        # ---- Ebenen-Sortierung fuer Zylinder/Kegel/Kugel -------------------
        levels = {}
        for v in vs:
            levels.setdefault(round(v[2], 4), []).append(v)

        # ---- Zylinder / Kegel (genau zwei z-Ebenen) ------------------------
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
                # Kegel mit Spitze oben (Radius2 = 0)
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

        # ---- UV-Kugel / Ellipsoid (ausgerichtete Achsen) -------------------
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

        # ---- Ico-Kugel ------------------------------------------------------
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
        ap("# --- Mesh-Daten ---")
        _pcb = getattr(self, "_progress_cb", None)
        _mtot = max(1, len(self.meshes))
        for mi, (name, info) in enumerate(self.meshes.items()):
            if _pcb is not None:
                try:
                    _pcb(58 + int(30 * mi / _mtot), "Generating mesh code")
                except Exception:
                    pass
            mv = f"mesh_{mi}"
            ap(f"# Mesh '{name}': {info['totvert']} Vertices, "
               f"{info['totpoly']} Polygone, {info['totedge']} Edges")
            _prim = getattr(self, "_prims", {}).get(name)
            if _prim is not None:
                _op, _params, _label = _prim
                ap(f"# Primitiv erkannt ({_label}) - statt Vertexliste:")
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
                ap(f"# TRUNCATED/OHNE GEOMETRIE: '{name}' wurde nicht "
                   f"eingebettet (Kompakt-Modus oder Budget-Limit).")
            else:
                _dup_of = None
                try:
                    _mkey = _mesh_geom_key(info)
                    _dup_of = _seen_geom.get(_mkey)
                    if _dup_of is None:
                        _seen_geom[_mkey] = mi
                except Exception:
                    _dup_of = None
                if _dup_of is not None:
                    # Identische Geometrie: Daten stehen schon oben, nur
                    # ein neues, unabhaengiges Mesh-Objekt daraus erzeugen.
                    ap(f"{mv} = bpy.data.meshes.new(name={name!r})")
                    ap(f"{mv}.from_pydata(_verts_{_dup_of}, [], "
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
                    ap(f"{mv}.from_pydata(_verts_{mi}, [], _polys_{mi})")
                    ap(f"{mv}.update()")
            if info["verts"] is not None:
                # Material-Indizes pro Polygon
                if info.get("material_indices") and any(info["material_indices"]):
                    ap(f"# Material-Index pro Polygon fuer '{name}':")
                    ap(f"for _p, _mi in zip({mv}.polygons, "
                       f"{info['material_indices']!r}): _p.material_index = _mi")
                # Smooth / Sharp
                if info.get("sharp_face") and not all(info["sharp_face"]):
                    ap("try:")
                    ap(f"    for _p, _s in zip({mv}.polygons, "
                       f"{info['sharp_face']!r}): _p.use_smooth = not bool(_s)")
                    ap("except Exception:")
                    ap("    pass")
                # UV-Layer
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
                # Zusatzdaten nur bei vollstaendiger Geometrie
                _full = len(info["verts"]) == info["totvert"]
                # Farb-Attribute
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
                    ap(f"# Farb-Attribut '{_ca['name']}' ({_bt}, {_dom})")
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

            # Material-Slots
            for slot_name in info.get("materials", []):
                if slot_name:
                    ap(f"{mv}.materials.append(bpy.data.materials[{slot_name!r}])")
                else:
                    ap(f"{mv}.materials.append(None)")
            if info.get("idprops"):
                ap(f"# Custom Properties von Mesh '{name}': "
                   f"{_dict_comment(info['idprops'])}")
            ap("")

    # -- Kurven ---------------------------------------------------------------
    def _gen_curves(self, L):
        if not self.curves:
            return
        ap = L.append
        ap("# --- Kurven / Text-Objekte ---")
        for ci, (name, info) in enumerate(self.curves.items()):
            cv = f"curve_{ci}"
            bpy_type = info["bpy_type"] if info["bpy_type"] in ("CURVE", "SURFACE", "FONT") else "CURVE"
            ap(f"{cv} = bpy.data.curves.new(name={name!r}, type={bpy_type!r})")
            props = info.get("props", {})
            if bpy_type == "FONT":
                if info.get("body"):
                    ap(f"{cv}.body = {info['body']!r}")
                if "fsize" in props:
                    ap(f"{cv}.size = {fnum(props['fsize'])}")
                if "ext1" in props:
                    ap(f"{cv}.extrude = {fnum(props['ext1'])}")
            else:
                if "resolu" in props:
                    ap(f"{cv}.resolution_u = {int(props['resolu'])}")
                if "resolv" in props:
                    ap(f"{cv}.resolution_v = {int(props['resolv'])}")
                if "ext1" in props:
                    ap(f"{cv}.extrude = {fnum(props['ext1'])}")
                _bdv = None
                if "ext2" in props:
                    _bdv = props["ext2"]
                elif "bevel_radius" in props:
                    _bdv = props["bevel_radius"]
                if _bdv is not None:
                    ap(f"{cv}.bevel_depth = {fnum(_bdv)}")
                    if "bevresol" in props:
                        ap(f"{cv}.bevel_resolution = {int(props['bevresol'])}")
                if "flag" in props:
                    ap(f"{cv}.dimensions = {('3D' if (int(props['flag']) & 1) else '2D')!r}")
                if "bevfac1" in props:
                    ap(f"# bevel/abgerundete Fase (Rohwert bevfac1): "
                       f"{_dict_comment({'bevfac1': props['bevfac1'], 'bevfac2': props.get('bevfac2')})}")
            for slot_name in info.get("materials", []):
                if slot_name:
                    ap(f"{cv}.materials.append(bpy.data.materials[{slot_name!r}])")
            # Splines
            for si, sp in enumerate(info.get("splines", [])):
                stype = SPLINE_TYPE_MAP.get(sp["type_int"], "POLY")
                # Splines aus der .blend haben Vorrang vor dem Default-Spline
                if si == 0 and bpy_type != "FONT":
                    ap(f"_sp = {cv}.splines[0] if {cv}.splines else {cv}.splines.new(type={stype!r})")
                else:
                    ap(f"_sp = {cv}.splines.new(type={stype!r})")
                ap(f"_sp.type = {stype!r}")
                if sp.get("flagu") is not None:
                    ap(f"_sp.use_cyclic_u = {bool(sp['flagu'] & 1)}"
                       f"  # Rohwert flagu={sp['flagu']}")
                if sp.get("flagv"):
                    ap(f"# flagv={sp['flagv']} (zyklisch in V-Richtung: "
                       f"{bool(sp['flagv'] & 1)})")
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
            if info.get("idprops"):
                ap(f"# Custom Properties der Kurve '{name}': "
                   f"{_dict_comment(info['idprops'])}")
            ap("")

    # -- Lampen & Kameras (eigene Methode: auch ohne Kurven noetig) -------
    def _gen_lamps_cameras(self, L):
        if not self.lamps and not self.cameras:
            return
        ap = L.append
        ap("# --- Lampen & Kameras ---")
        for li, (name, info) in enumerate(self.lamps.items()):
            lv = f"lamp_{li}"
            lt = LAMP_TYPE_MAP.get(info["type_int"], "POINT")
            ap(f"{lv} = bpy.data.lights.new(name={name!r}, type={lt!r})")
            if info.get("energy") is not None:
                ap(f"{lv}.energy = {fnum(info['energy'])}")
            if info.get("color"):
                ap(f"{lv}.color = {vec_repr(info['color'], 3)}")
            ap(f"# Lampen-Rohwerte '{name}': {_dict_comment(info.get('props', {}))}")
            ap("")
        for ci2, (name, info) in enumerate(self.cameras.items()):
            cv2 = f"camera_{ci2}"
            ap(f"{cv2} = bpy.data.cameras.new(name={name!r})")
            p = info.get("props", {})
            if "type" in p:
                ct = CAMERA_TYPE_MAP.get(int(p["type"]))
                if ct:
                    ap(f"{cv2}.type = {ct!r}")
            if "lens" in p:
                ap(f"{cv2}.lens = {fnum(p['lens'])}")
            if "ortho_scale" in p:
                ap(f"{cv2}.ortho_scale = {fnum(p['ortho_scale'])}")
            if "clip_start" in p:
                ap(f"{cv2}.clip_start = {fnum(p['clip_start'])}")
            if "clip_end" in p:
                ap(f"{cv2}.clip_end = {fnum(p['clip_end'])}")
            if "sensor_width" in p:
                ap(f"{cv2}.sensor_width = {fnum(p['sensor_width'])}")
            ap(f"# Kamera-Rohwerte '{name}': {_dict_comment(p)}")
            ap("")

    # -- Lattice / Meta / PointCloud / Volume / Speaker -----------------------
    def _gen_simple_data(self, L):
        if not self.simple_data:
            return
        ap = L.append
        ap("# --- Uebrige Daten (Gitter, Meta, Punkte, Volumen, Lautsprecher) ---")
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
                    ap(f"# Punktwolke '{name}': {info.get('totpoint')} Punkte "
                       f"ueber Temp-Mesh + convert erzeugt")
                    ap(f"{var} = bpy.data.objects.new({name!r} + '_tmp', "
                       f"bpy.data.meshes.new({name!r} + '_tmpmesh'))")
                    ap(f"bpy.context.collection.objects.link({var})")
                    ap(f"{var}.data.from_pydata({pos_repr}, [], [])")
                    ap(f"{var}.data.update()")
                    ap(f"bpy.ops.object.select_all(action='DESELECT')")
                    ap(f"{var}.select_set(True)")
                    ap(f"bpy.context.view_layer.objects.active = {var}")
                    ap(f"bpy.ops.object.convert(target='POINTCLOUD')")
                    # convert ersetzt das Objekt durch ein PointCloud-Objekt:
                    # Datablock uebernehmen, Temp-Objekt entfernen (das
                    # eigentliche Objekt legt die Objekt-Sektion an).
                    ap(f"_pc_obj = bpy.context.view_layer.objects.active")
                    ap(f"{var} = _pc_obj.data")
                    ap(f"{var}.name = {name!r}")
                    ap(f"bpy.data.objects.remove(_pc_obj)")
                    ap(f"# {name}: {info.get('totpoint')} Punkte konvertiert")
                else:
                    ap(f"{var} = bpy.data.pointclouds.new(name={name!r})")
                    ap(f"# Punktwolke '{name}': {info.get('totpoint', 0)} Punkte "
                       f"(Positionen nicht extrahierbar)")
            elif cat == "VOLUME":
                ap(f"{var} = bpy.data.volumes.new(name={name!r})")
                ap(f"# Volumen-Rohwerte: {_dict_comment(info.get('props', {}))}")
            elif cat == "SPEAKER":
                ap(f"{var} = bpy.data.sounds.new(name={name!r})")
                ap(f"# Lautsprecher-Rohwerte: {_dict_comment(info.get('props', {}))}")
            else:
                ap(f"# Datenblock '{name}' vom Typ '{cat}' "
                   f"(Rohwerte: {_dict_comment(info.get('props', {}))})")
                ap(f"{var} = None  # {cat}-Datentyp wird hier nicht erzeugt")
            ap("")

    # -- Armature-Daten (Bones kommen spaeter im Edit-Mode) ---------------------
    def _gen_armatures_data(self, L):
        if not self.armatures:
            return
        ap = L.append
        ap("# --- Armature-Daten (Bones siehe unten) ---")
        for ai, (name, info) in enumerate(self.armatures.items()):
            ap(f"armdata_{ai} = bpy.data.armatures.new(name={name!r})")
            ap("")

    # -- Collections erzeugen ---------------------------------------------------
    def _gen_collections_create(self, L):
        if not self.collections:
            return
        ap = L.append
        ap("# --- Collections ---")
        self._col_vars = {}
        for ci, name in enumerate(self.collections.keys()):
            var = f"col_{ci}"
            self._col_vars[name] = var
            ap(f"{var} = bpy.data.collections.new(name={name!r})")
        # Hierarchie
        child_set = set()
        for cname, cinfo in self.collections.items():
            if cname not in self._col_vars:
                continue
            for child in cinfo["children"]:
                if child in self._col_vars:
                    ap(f"{self._col_vars[cname]}.children.link({self._col_vars[child]})")
                    child_set.add(child)
        for cname, var in self._col_vars.items():
            if cname not in child_set:
                ap(f"bpy.context.scene.collection.children.link({var})")
        ap("")

    # -- Objekte ------------------------------------------------------------------
    def _data_var_for(self, info):
        name = info.get("data_name")
        cls = info.get("data_class")
        if name is None:
            return "None"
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

    def _gen_gn_trees(self, L):
        if not self.gn_trees:
            return
        ap = L.append
        ap("# --- Geometry Nodes (Node-Gruppen) ---")
        self._gn_vars = {}
        for gi, (tname, tree) in enumerate(self.gn_trees.items()):
            gv = f"gn_{gi}"
            self._gn_vars[tname] = gv
            ntv = f"nt_gn{gi}"
            create = [
                f"{ntv} = bpy.data.node_groups.new(name={tname!r}, type='GeometryNodeTree')",
                f"{gv} = {ntv}",
                f"for _n in list({ntv}.nodes): {ntv}.nodes.remove(_n)",
            ]
            for sock in tree.get("interface", []):
                _io = "OUTPUT" if (sock.get("flag", 1) & 2) else "INPUT"
                _st = sock.get("socket_type") or "NodeSocketGeometry"
                create.append(
                    f"try: {ntv}.interface.new_socket(name={sock['name']!r}, "
                    f"in_out={_io!r}, socket_type={_st!r})")
                create.append("except Exception: pass")
            self._gen_node_tree(L, tree, gv, f"gn{gi}", create_lines=create)
            ap("")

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
        ap("# --- Objekte ---")
        self._obj_vars = {}
        _mesh_extras_done = set()
        _mesh_vgroup_sig = {}
        for oi, info in enumerate(self.objects_info):
            ov = f"obj_{oi}"
            self._obj_vars[info["name"]] = ov
            # VG-Signatur dieses Objekts: in Blender >= 4.0 haengen
            # Gruppen am Mesh (geteilt), in Legacy-Dateien pro Objekt.
            # Weicht sie vom ersten Nutzer ab, bekommt dieses Objekt
            # eine Mesh-Kopie, damit es keine fremden Gruppen erbt.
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
            # Ein leeres Objekt fuer unbekannte Datentypen, damit der Rest laeuft
            ap(f"{ov} = bpy.data.objects.new(name={info['name']!r}, "
               f"object_data={_clone_var or _dvar})")
            ap(f"bpy.context.scene.collection.objects.link({ov})")
            for cname in info.get("collections", []):
                if hasattr(self, "_col_vars") and cname in self._col_vars:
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
            # Vertex-Gruppen (gehoeren zum Objekt, nicht zum Mesh)
            _minfo = self.meshes.get(info.get("data_name") or "")
            _dname = info.get("data_name") or ""
            _first_mesh_use = _dname not in _mesh_extras_done
            _mesh_extras_done.add(_dname)
            if _can_groups and (_first_mesh_use or _clone_var is not None):
                if _clone_var is not None:
                    ap(f"{ov}.vertex_groups.clear()")
                if _desired0:
                    ap(f"# Vertex-Gruppen von '{info['name']}':")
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
            # Shape Keys (gehoeren zum Objekt; Basis = aktuelle Mesh-Koordinaten)
            if (_first_mesh_use and _minfo and info.get("data_class") == "Mesh"
                    and _minfo.get("verts")
                    and len(_minfo["verts"]) == _minfo["totvert"]
                    and _minfo.get("shape_keys")):
                ap(f"# Shape Keys von '{info['name']}':")
                ap(f"{ov}.shape_key_add(name='Basis', from_mix=False)")
                for _sk in _minfo["shape_keys"]:
                    ap(f"_kb = {ov}.shape_key_add("
                       f"name={_sk['name']!r}, from_mix=False)")
                    for _idx, _co in _sk["points"]:
                        ap(f"_kb.data[{_idx}].co = {vec_repr(_co, 3)}")
                    if _sk.get("value") is not None:
                        ap(f"_kb.value = {fnum(_sk['value'])}")
                    if (_sk.get("slider_min") is not None
                            and _sk.get("slider_max") is not None
                            and (_sk["slider_min"], _sk["slider_max"]) != (0.0, 1.0)):
                        ap(f"_kb.slider_min = {fnum(_sk['slider_min'])}")
                        ap(f"_kb.slider_max = {fnum(_sk['slider_max'])}")
            # Objekt-Material-Slots (falls abweichend vom Mesh)
            _mobj = [s for s in info.get("materials_obj", []) if s]
            if _mobj:
                ap(f"# Material-Slots auf Objekt '{info['name']}' verlinkt "
                   f"(OBJECT-Link): {_dict_comment({'slots': info['materials_obj']})}")
            # Custom Properties
            for pk, pv in (info.get("idprops") or {}).items():
                if pv is not None:
                    ap(f"{ov}[{pk!r}] = {py_repr(pv)}")
            ap("")
        # Parenting danach (alle Eltern existieren jetzt)
        ap("# --- Parenting ---")
        for info in self.objects_info:
            if info.get("parent_name") and info["parent_name"] in self._obj_vars:
                ov = self._obj_vars[info["name"]]
                ap(f"{ov}.parent = {self._obj_vars[info['parent_name']]}")
                pinv = info.get("parentinv") or ()
                if len(pinv) == 16 and not all(
                        abs(pinv[i * 4 + j] - (1.0 if i == j else 0.0)) < 1e-9
                        for i in range(4) for j in range(4)):
                    rows = [vec_repr(pinv[i * 4:(i + 1) * 4], 4) for i in range(4)]
                    ap("from mathutils import Matrix as _Matrix")
                    ap(f"{ov}.matrix_parent_inverse = _Matrix(({', '.join(rows)}))")
        ap("")

    # -- Armature-Bones ---------------------------------------------------------
    def _gen_armature_bones(self, L):
        # Finde Objekt-Variablen fuer Armaturen
        targets = []
        for info in self.objects_info:
            if info.get("data_class") in ("bArmature", "Armature") \
                    and info.get("data_name") in self.armatures:
                targets.append(info)
        if not targets:
            return
        ap = L.append
        ap("# --- Armature-Bones ---")
        for info in targets:
            ov = self._obj_vars.get(info["name"])
            arm = self.armatures[info["data_name"]]
            if not ov or not arm.get("bones"):
                continue
            ap(f"bpy.context.view_layer.objects.active = {ov}")
            ap(f"{ov}.select_set(True)")
            ap("bpy.ops.object.mode_set(mode='EDIT')")
            ap(f"_arm = {ov}.data")
            for bi, bone in enumerate(arm["bones"]):
                ap(f"_eb = _arm.edit_bones.new({bone['name']!r})")
                ap(f"_eb.head = {vec_repr(bone['head'], 3)}")
                ap(f"_eb.tail = {vec_repr(bone['tail'], 3)}")
                if bone.get("roll"):
                    ap(f"_eb.roll = {fnum(bone['roll'])}")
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
                    if not _con.get("bpy_type"):
                        ap(f"# Knochen-Constraint '{_con['name']}' ({_con['class']}) Rohwerte: {_dict_comment(_con.get('props', {}))} Refs: {_dict_comment(_con.get('refs', {}))}")
                        continue
                    _cv = f"{ov}_bcon"
                    ap(f"{_cv} = None")
                    ap("try:")
                    ap(f"    {_cv} = {_pbv}.constraints.new(type={_con['bpy_type']!r})")
                    ap(f"    {_cv}.name = {_con['name']!r}")
                    ap("except Exception: pass")
                    ap(f"if {_cv}:")
                    _ind = "    "
                    _p = _con.get("props", {}) or {}
                    _refs = _con.get("refs", {}) or {}
                    if _con.get("enforce") is not None:
                        ap(f"{_ind}{_cv}.influence = {fnum(_con['enforce'])}")
                    _bt = _con["bpy_type"]
                    if _bt in ("LIMIT_LOCATION", "LIMIT_SCALE"):
                        for _axl in ("x", "y", "z"):
                            if _p.get("min" + _axl) is not None:
                                ap(f"{_ind}{_cv}.min_{_axl} = {fnum(_p['min' + _axl])}")
                            if _p.get("max" + _axl) is not None:
                                ap(f"{_ind}{_cv}.max_{_axl} = {fnum(_p['max' + _axl])}")
                        _fl = int_val(_p.get("flag"))
                        for _axl, _bmn, _bmx in (("x", 1, 2), ("y", 4, 8), ("z", 16, 32)):
                            ap(f"{_ind}{_cv}.use_min_{_axl} = {bool(_fl & _bmn)}")
                            ap(f"{_ind}{_cv}.use_max_{_axl} = {bool(_fl & _bmx)}")
                    elif _bt == "LIMIT_ROTATION":
                        for _axl in ("x", "y", "z"):
                            if _p.get("min" + _axl) is not None:
                                ap(f"{_ind}{_cv}.min_{_axl} = {fnum(_p['min' + _axl])}")
                            if _p.get("max" + _axl) is not None:
                                ap(f"{_ind}{_cv}.max_{_axl} = {fnum(_p['max' + _axl])}")
                        _fl = int_val(_p.get("flag"))
                        for _axl, _bit in (("x", 1), ("y", 2), ("z", 4)):
                            ap(f"{_ind}{_cv}.use_limit_{_axl} = {bool(_fl & _bit)}")
                    elif _bt in ("TRACK_TO", "DAMPED_TRACK", "LOCKED_TRACK"):
                        _ax = _con.get("axes") or {}
                        _tmap = ["TRACK_X", "TRACK_Y", "TRACK_Z",
                                 "TRACK_NEGATIVE_X", "TRACK_NEGATIVE_Y",
                                 "TRACK_NEGATIVE_Z"]
                        _umap = ["UP_X", "UP_Y", "UP_Z"]
                        _lmap = ["LOCK_X", "LOCK_Y", "LOCK_Z"]
                        if (_ax.get("track_axis") is not None
                                and 0 <= _ax["track_axis"] < 6):
                            ap(f"{_ind}{_cv}.track_axis = {_tmap[_ax['track_axis']]!r}")
                        if (_ax.get("up_axis") is not None
                                and 0 <= _ax["up_axis"] < 3):
                            ap(f"{_ind}{_cv}.up_axis = {_umap[_ax['up_axis']]!r}")
                        if (_ax.get("lock_axis") is not None
                                and 0 <= _ax["lock_axis"] < 3):
                            ap(f"{_ind}{_cv}.lock_axis = {_lmap[_ax['lock_axis']]!r}")
                    elif _bt in ("COPY_LOCATION", "COPY_ROTATION", "COPY_SCALE"):
                        _cfl = int_val(_p.get("flag"), 7)
                        for _axl, _bit in (("x", 1), ("y", 2), ("z", 4)):
                            ap(f"{_ind}{_cv}.use_{_axl} = {bool(_cfl & _bit)}")
                        if _bt == "COPY_SCALE" and _p.get("power") is not None:
                            ap(f"{_ind}{_cv}.power = {fnum(_p['power'])}")
                    elif _bt == "IK":
                        if _p.get("rootbone") is not None:
                            ap(f"{_ind}{_cv}.chain_count = {int_val(_p['rootbone'])}")
                        if _p.get("poleangle") is not None:
                            ap(f"{_ind}{_cv}.pole_angle = {fnum(_p['poleangle'])}")
                        if _p.get("iterations") is not None:
                            ap(f"{_ind}if hasattr({_cv}, 'iterations'): {_cv}.iterations = {int_val(_p['iterations'])}")
                        _ifl = int_val(_p.get("flag"))
                        ap(f"{_ind}if hasattr({_cv}, 'use_stretch'): {_cv}.use_stretch = {bool(_ifl & 1)}")
                    elif _bt == "CHILD_OF":
                        _flat = []
                        def _fin(_x):
                            if isinstance(_x, (list, tuple)):
                                for _y in _x:
                                    _fin(_y)
                            else:
                                _flat.append(_x)
                        _fin(_p.get("inverse_matrix") or ())
                        if len(_flat) == 16:
                            _rows = [vec_repr(tuple(_flat[_i * 4:(_i + 1) * 4]), 4) for _i in range(4)]
                            ap(f"{_ind}from mathutils import Matrix as _Matrix")
                            ap(f"{_ind}{_cv}.inverse_matrix = _Matrix(({', '.join(_rows)}))")
                    elif _bt == "FLOOR":
                        if _p.get("offset") is not None:
                            ap(f"{_ind}{_cv}.offset = {fnum(_p['offset'])}")
                    elif _bt == "SHRINKWRAP":
                        _sd = _p.get("distance", _p.get("dist"))
                        if _sd is not None:
                            ap(f"{_ind}if hasattr({_cv}, 'distance'): {_cv}.distance = {fnum(_sd)}")
                    elif _bt in ("TRANSFORM", "ARMATURE", "ACTION"):
                        ap(f"{_ind}# (Details dieses Constraint-Typs werden nicht uebernommen)")
                    _tref = _refs.get("target") or _refs.get("tar")
                    if _tref and _tref in self._obj_vars:
                        ap(f"{_ind}{_cv}.target = {self._obj_vars[_tref]}")
                        _sub = _p.get("subtarget")
                        if isinstance(_sub, str) and _sub:
                            ap(f"{_ind}{_cv}.subtarget = {_sub!r}")
                    _pref = _refs.get("poletar") or _refs.get("pole_target")
                    if _pref and _pref in self._obj_vars:
                        ap(f"{_ind}if hasattr({_cv}, 'pole_target'): {_cv}.pole_target = {self._obj_vars[_pref]}")
            ap(f"{ov}.select_set(False)")
            ap("")

    # -- Modifier & Constraints ----------------------------------------------------
    # Bekannte 1:1-Feld->Attribut-Mappings (Rest als Kommentar)
    MOD_MAP = {
        "BevelModifierData": {"value": "width", "res": "segments",
                              "profile": "profile", "bevel_angle": "angle"},
        "SubsurfModifierData": {"levels": "levels", "renderLevels": "render_levels"},
        "DecimateModifierData": {"ratio": "ratio", "decimate_type": None},
        "ArrayModifierData": {"count": "count"},
        "SolidifyModifierData": {"offset": "thickness", "offset_fac": "offset"},
        "MirrorModifierData": {},
        "BooleanModifierData": {},
        "ScrewModifierData": {"angle": "angle", "steps": "steps",
                              "render_steps": "render_steps",
                              "screw_offset": "screw_offset"},
        "SimpleDeformModifierData": {"angle": "angle", "factor": "factor"},
        "CastModifierData": {"factor": "factor", "radius": "radius"},
        "SmoothModifierData": {"factor": "factor", "iterations": "iterations"},
        "CorrectiveSmoothModifierData": {"factor": "factor", "iterations": "iterations"},
        "WeightedNormalModifierData": {"weight": "weight", "keep_sharp": "keep_sharp"},
        "WireframeModifierData": {"thickness": "thickness", "offset": "offset",
                                  "use_replace": "use_replace"},
        "EdgeSplitModifierData": {"split_angle": "split_angle"},
        "ShrinkwrapModifierData": {"distance": "distance"},
        "MultiresModifierData": {"levels": "levels", "render_levels": "render_levels"},
        "MultiResModifierData": {"levels": "levels", "render_levels": "render_levels"},
        "OceanModifierData": {},
        "ParticleSystemModifierData": {},
        "UVWarpModifierData": {},
        "HookModifierData": {},
        "LatticeModifierData": {},
        "CurveModifierData": {},
        "ExplodeModifierData": {},
        "SmokeModifierData": {},
        "SoftBodyModifierData": {},
        "SoftbodyModifierData": {},
        "FluidsimModifierData": {},
        "SurfaceModifierData": {},
        "ClothModifierData": {},
        "CollisionModifierData": {},
        "DynamicPaintModifierData": {},
        "MaskModifierData": {},
        "BuildModifierData": {},
        "MeshSequenceCacheModifierData": {},
        "NurbsPathModifierData": {},
        "GreasePencilModifierData": {},
    }


    def _gen_rigid_bodies(self, L):
        _rw = getattr(self, "rigid_world", None)
        _robjs = [i for i in self.objects_info if i.get("rigid")]
        if _rw is None and not _robjs:
            return
        ap = L.append
        ap("# --- Rigid-Body-Physik ---")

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
                ap(f"bpy.context.view_layer.objects.active = {ov}")
                ap(f"{ov}.select_set(True)")
                ap("try:")
                ap(f"    bpy.ops.rigidbody.object_add(type={_typ!r})")
                ap("except Exception: pass")
                ap(f"{ov}.select_set(False)")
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

    def _gen_modifiers_constraints(self, L):
        ap = L.append
        has = any(i.get("modifiers") or i.get("constraints")
                  for i in self.objects_info)
        if not has:
            return
        ap("# --- Modifier & Constraints ---")
        for info in self.objects_info:
            ov = self._obj_vars.get(info["name"])
            if not ov:
                continue
            for mod in info.get("modifiers", []):
                if mod["bpy_type"] in MODIFIER_SKIP_TYPES:
                    ap(f"# Modifier '{mod['name']}' ({mod['bpy_type']}) wird von "
                       f"modernen Blender-Versionen nicht mehr unterstuetzt - "
                       f"uebersprungen")
                    continue
                mv = f"{ov}_mod"
                ap(f"{mv} = {ov}.modifiers.new(name={mod['name']!r}, "
                   f"type={mod['bpy_type']!r})")
                mapping = self.MOD_MAP.get(mod["class"], {})
                used = set()
                for field, attr in mapping.items():
                    if attr and field in mod["props"]:
                        v = mod["props"][field]
                        if isinstance(v, float):
                            ap(f"if hasattr({mv}, {attr!r}): {mv}.{attr} = {fnum(v)}")
                        elif isinstance(v, int):
                            ap(f"if hasattr({mv}, {attr!r}): {mv}.{attr} = {v}")
                        elif isinstance(v, tuple):
                            ap(f"if hasattr({mv}, {attr!r}): {mv}.{attr} = {vec_repr(v)}")
                        used.add(field)
                # Spezialfaelle
                if mod["class"] == "BooleanModifierData":
                    op = mod["props"].get("operation")
                    opmap = {0: "DIFFERENCE", 1: "UNION", 2: "INTERSECT"}
                    if op in opmap:
                        ap(f"{mv}.operation = {opmap[op]!r}")
                        used.add("operation")
                    if "object" in mod.get("refs", {}):
                        ref = mod["refs"]["object"]
                        if ref in self._obj_vars:
                            ap(f"{mv}.object = {self._obj_vars[ref]}")
                if mod["class"] == "MirrorModifierData":
                    if "mirror_object" in mod.get("refs", {}):
                        ref = mod["refs"]["mirror_object"]
                        if ref in self._obj_vars:
                            ap(f"{mv}.mirror_object = {self._obj_vars[ref]}")
                    _mf = int_val(mod["props"].get("flag"))
                    _ax = (bool(_mf & 8), bool(_mf & 16), bool(_mf & 32))
                    if _ax != (True, False, False):
                        ap(f"{mv}.use_axis = {_ax!r}")
                    _bx = (bool(_mf & 256), bool(_mf & 512), bool(_mf & 1024))
                    if any(_bx):
                        ap(f"{mv}.use_bisect_axis = {_bx!r}")
                    _fx = (bool(_mf & 2048), bool(_mf & 4096), bool(_mf & 8192))
                    if any(_fx):
                        ap(f"{mv}.use_bisect_flip_axis = {_fx!r}")
                    if _mf & 1:
                        ap(f"{mv}.use_clip = True")
                    if not (_mf & 64):
                        ap(f"{mv}.use_mirror_vertex_groups = False")
                    if _mf & 128:
                        ap(f"{mv}.use_mirror_merge = False")
                    if _mf & 6:
                        ap(f"# Mirror-Flag: unbekannte Bits ({_mf & 6}) nicht uebernommen")
                    used.add("flag")
                    used.add("axis")
                    _mtv = mod["props"].get("tolerance")
                    if _mtv is not None and abs(float(_mtv) - 0.001) > 1e-9:
                        ap(f"{mv}.merge_threshold = {fnum(float(_mtv))}")
                        used.add("tolerance")
                    _btv = mod["props"].get("bisect_threshold")
                    if _btv is not None and abs(float(_btv) - 0.001) > 1e-9:
                        ap(f"{mv}.bisect_threshold = {fnum(float(_btv))}")
                        used.add("bisect_threshold")
                if mod["class"] == "CastModifierData":
                    ct = mod["props"].get("cast_type")
                    cmap = {0: "SPHERE", 1: "CYLINDER", 2: "CUBOID"}
                    if ct in cmap:
                        ap(f"{mv}.cast_type = {cmap[ct]!r}")
                        used.add("cast_type")
                if mod["class"] == "SimpleDeformModifierData":
                    dm = mod["props"].get("deform_method")
                    dmap = {0: "BEND", 1: "TWIST", 2: "TAPER", 3: "STRETCH", 4: "LATTICE"}
                    if dm in dmap:
                        ap(f"{mv}.deform_method = {dmap[dm]!r}")
                        used.add("deform_method")
                if mod["class"] == "NodesModifierData":
                    _ng = mod.get("refs", {}).get("node_group")
                    _gv = getattr(self, "_gn_vars", {}).get(_ng or "")
                    if _gv:
                        ap(f"{mv}.node_group = {_gv}")
                _ref_attrs = {
                    "ArmatureModifierData": (("object", "object"),),
                    "ArrayModifierData": (("object", "object"),
                                          ("offset_ob", "offset_object"),
                                          ("offset_object", "offset_object"),
                                          ("start_cap", "start_cap"),
                                          ("end_cap", "end_cap"),
                                          ("curve_ob", "curve")),
                    "CurveModifierData": (("object", "object"),),
                    "LatticeModifierData": (("object", "object"),),
                    "HookModifierData": (("object", "object"),),
                    "ShrinkwrapModifierData": (("target", "target"),),
                    "UVWarpModifierData": (("object", "object"),),
                }
                for _rf, _at in _ref_attrs.get(mod["class"], ()):
                    if _rf in mod.get("refs", {}):
                        _tgt = mod["refs"][_rf]
                        if _tgt in self._obj_vars:
                            ap(f"if hasattr({mv}, {_at!r}): "
                               f"{mv}.{_at} = {self._obj_vars[_tgt]}")
                if mod["class"] == "ArrayModifierData":
                    # Blender >= 5.0 DNA: scale=relativ, offset=konstant,
                    # offset_type-Bits 1=konstant, 2=relativ, 4=Objekt.
                    # Blender <= 4.x DNA: offset_u=relativ, offset_v=konstant.
                    _pr = mod["props"]
                    _rel = _const = None
                    _bc = _br = _bo = False
                    if "scale" in _pr or "offset_type" in _pr:
                        _rel = _pr.get("scale")
                        _const = _pr.get("offset")
                        _ot = int_val(_pr.get("offset_type"))
                        _bc, _br, _bo = bool(_ot & 1), bool(_ot & 2), bool(_ot & 4)
                    elif "offset_u" in _pr or "offset_v" in _pr:
                        _rel = _pr.get("offset_u")
                        _const = _pr.get("offset_v")
                        _fl = int_val(_pr.get("flag"))
                        _bc, _br, _bo = bool(_fl & 2), bool(_fl & 1), bool(_fl & 4)
                    if isinstance(_rel, tuple) and _rel != (1.0, 0.0, 0.0):
                        ap(f"if hasattr({mv}, 'relative_offset_displace'): {mv}.relative_offset_displace = {vec_repr(_rel, 3)}")
                    if isinstance(_const, tuple) and _const != (0.0, 0.0, 0.0):
                        ap(f"if hasattr({mv}, 'constant_offset_displace'): {mv}.constant_offset_displace = {vec_repr(_const, 3)}")
                    if _bc:
                        ap(f"if hasattr({mv}, 'use_constant_offset'): {mv}.use_constant_offset = True")
                    if _bo:
                        ap(f"if hasattr({mv}, 'use_object_offset'): {mv}.use_object_offset = True")
                    if _br:
                        ap(f"if hasattr({mv}, 'use_relative_offset'): {mv}.use_relative_offset = True")
                    _ft = int_val(_pr.get("fit_type"))
                    if _ft == 1:
                        ap(f"if hasattr({mv}, 'fit_type'): {mv}.fit_type = 'FIT_LENGTH'")
                        if isinstance(_pr.get("length"), (int, float)):
                            ap(f"if hasattr({mv}, 'fit_length'): {mv}.fit_length = {fnum(float(_pr['length']))}")
                    elif _ft == 2:
                        ap(f"if hasattr({mv}, 'fit_type'): {mv}.fit_type = 'FIT_CURVE'")

                # Physik-Einstellungen aus den Settings-Structs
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
                rest = {k: v for k, v in mod["props"].items() if k not in used}
                if rest:
                    ap(f"# Modifier '{mod['name']}' ({mod['class']}) Rohwerte: "
                       f"{_dict_comment(rest)}"
                       f"{' Refs: ' + _dict_comment(mod['refs']) if mod.get('refs') else ''}")
            for con in info.get("constraints", []):
                if not con.get("bpy_type"):
                    ap(f"# Constraint '{con['name']}' ({con['class']}) "
                       f"Rohwerte: {_dict_comment(con.get('props', {}))} "
                       f"Refs: {_dict_comment(con.get('refs', {}))}")
                    continue
                cv = f"{ov}_con"
                ap(f"{cv} = {ov}.constraints.new(type={con['bpy_type']!r})")
                ap(f"{cv}.name = {con['name']!r}")
                if con.get("enforce") is not None:
                    ap(f"{cv}.influence = {fnum(con['enforce'])}")
                p = con.get("props", {})
                refs = con.get("refs", {})
                if con["bpy_type"] == "LIMIT_LOCATION":
                    ap(f"{cv}.min_x = {fnum(p.get('xmin', 0))}")
                    ap(f"{cv}.max_x = {fnum(p.get('xmax', 0))}")
                    ap(f"{cv}.min_y = {fnum(p.get('ymin', 0))}")
                    ap(f"{cv}.max_y = {fnum(p.get('ymax', 0))}")
                    ap(f"{cv}.min_z = {fnum(p.get('zmin', 0))}")
                    ap(f"{cv}.max_z = {fnum(p.get('zmax', 0))}")
                    fl = int(p.get("flag", 0))
                    ap(f"{cv}.use_min_x = {bool(fl & 1)}")
                    ap(f"{cv}.use_max_x = {bool(fl & 2)}")
                    ap(f"{cv}.use_min_y = {bool(fl & 4)}")
                    ap(f"{cv}.use_max_y = {bool(fl & 8)}")
                    ap(f"{cv}.use_min_z = {bool(fl & 16)}")
                    ap(f"{cv}.use_max_z = {bool(fl & 32)}")
                elif con["bpy_type"] == "LIMIT_ROTATION":
                    ap(f"# Limit-Rotation Rohwerte: {_dict_comment(p)}")
                elif con["bpy_type"] in ("TRACK_TO", "DAMPED_TRACK",
                                         "LOCKED_TRACK"):
                    _ax = con.get("axes") or {}
                    _tmap = ["TRACK_X", "TRACK_Y", "TRACK_Z",
                             "TRACK_NEGATIVE_X", "TRACK_NEGATIVE_Y",
                             "TRACK_NEGATIVE_Z"]
                    _umap = ["UP_X", "UP_Y", "UP_Z"]
                    _lmap = ["LOCK_X", "LOCK_Y", "LOCK_Z"]
                    if (_ax.get("track_axis") is not None
                            and 0 <= _ax["track_axis"] < 6):
                        ap(f"{cv}.track_axis = {_tmap[_ax['track_axis']]!r}")
                    if (_ax.get("up_axis") is not None
                            and 0 <= _ax["up_axis"] < 3):
                        ap(f"{cv}.up_axis = {_umap[_ax['up_axis']]!r}")
                    if (_ax.get("lock_axis") is not None
                            and 0 <= _ax["lock_axis"] < 3):
                        ap(f"{cv}.lock_axis = {_lmap[_ax['lock_axis']]!r}")
                elif con["bpy_type"] in ("COPY_LOCATION", "COPY_ROTATION", "COPY_SCALE"):
                    _cfl = int(p.get("flag", 7))
                    for _axl, _bit in (("x", 1), ("y", 2), ("z", 4)):
                        ap(f"{cv}.use_{_axl} = {bool(_cfl & _bit)}")
                    if con["bpy_type"] == "COPY_SCALE" and p.get("power") is not None:
                        ap(f"{cv}.power = {fnum(p['power'])}")
                else:
                    ap(f"# Constraint '{con['name']}' Rohwerte: {_dict_comment(p)}")
                _tref = refs.get("target") or refs.get("tar")
                if _tref and _tref in self._obj_vars:
                    ap(f"{cv}.target = {self._obj_vars[_tref]}")
                    _sub = p.get("subtarget")
                    if _sub:
                        ap(f"{cv}.subtarget = {_sub!r}")
                if refs and con["bpy_type"] != "LIMIT_LOCATION" and not _tref:
                    ap(f"# Constraint-Refs '{con['name']}': {_dict_comment(refs)}")
            ap("")

    # -- Animation (Keyframes pro Wert) & Driver ------------------------------------
    def _gen_animation(self, L):
        if not self.options.get("include_animation", True):
            return
        ap = L.append
        ap("# --- Animation & Driver ---")
        # Aktionen den Objekten zuweisen + Keyframes als Wert-Zuweisungen
        for info in self.objects_info:
            ov = self._obj_vars.get(info["name"])
            if not ov:
                continue
            act_name = info.get("action_name")
            act = self.actions.get(act_name) if act_name else None
            if act and act.get("fcurves"):
                ap(f"# Animation von '{info['name']}': Action '{act_name}'")
                ap(f"if not {ov}.animation_data: {ov}.animation_data_create()")
                ap(f"_act = bpy.data.actions.new(name={act_name!r})")
                ap(f"{ov}.animation_data.action = _act")
                ap(f"_act.frame_range = ({fnum(act.get('frame_start') or 1)}, "
                   f"{fnum(act.get('frame_end') or 250)})") if False else None
                for fc in act["fcurves"]:
                    path = fc["rna_path"]
                    idx = fc["array_index"]
                    for k in fc["keys"]:
                        frame = k["frame"]
                        val = k["value"]
                        interp = INTERP_MAP.get(k.get("ipo"), "BEZIER")
                        ap(f"# Key: {path}[{idx}] Frame {fnum(frame)} = "
                           f"{fnum(val)} (Interpolation: {interp})")
                        target = self._keyframe_target_code(ov, path, idx, val)
                        if target:
                            ap(target)
                            ap(f"{ov}.keyframe_insert(data_path={path!r}, "
                               f"index={idx}, frame={fnum(frame)})")
                        else:
                            ap(f"# (Pfad '{path}' wird hier nicht direkt gesetzt - "
                               f"siehe Key-Kommentar oben)")
                # Basiswerte wiederherstellen: keyframe_insert laesst die
                # Property auf dem zuletzt gesetzten Key-Wert stehen.
                ap(f"# Basiswerte des Objekts wiederherstellen "
                   f"(keyframe_insert laesst Property auf letztem Key)")
                for _restore_path, _rkey in (("location", "loc"),
                                              ("rotation_euler", "rot"),
                                              ("scale", "scale")):
                    _rval = info.get(_rkey)
                    if _rval is not None:
                        ap(f"try: {ov}.{_restore_path} = {vec_repr(_rval, 3)}")
                        ap("except Exception: pass")
                ap("")
            # Driver des Objekts
            for drv in info.get("drivers", []):
                path = drv["rna_path"]
                idx = drv["array_index"]
                ap(f"# Driver von '{info['name']}': {path}[{idx}]")
                ap(f"_drv = {ov}.driver_add({path!r}, {idx})")
                ap(f"_drv.driver.type = {DRIVER_TYPE_MAP.get(drv['type_int'], 'SCRIPTED')!r}")
                if drv.get("expression"):
                    ap(f"_drv.driver.expression = {drv['expression']!r}")
                for vi, var in enumerate(drv.get("variables", [])):
                    ap(f"_var = _drv.driver.variables.new()")
                    ap(f"_var.name = {var['name']!r}")
                    ap(f"_var.type = {DRIVER_VAR_TYPE_MAP.get(var['type_int'], 'SINGLE_PROP')!r}")
                    for ti, t in enumerate(var.get("targets", [])):
                        if t.get("id_name") and t["id_name"] in self._obj_vars:
                            ap(f"_var.targets[{ti}].id = {self._obj_vars[t['id_name']]}")
                        elif t.get("id_name"):
                            ap(f"# Driver-Ziel-ID '{t['id_name']}' "
                               f"(Typ-Int {t.get('idtype_int')}) nicht als Objekt gefunden")
                        if t.get("data_path"):
                            ap(f"_var.targets[{ti}].data_path = {t['data_path']!r}")
                        if t.get("pchan_name"):
                            ap(f"# Driver-Ziel-Bone: {t['pchan_name']!r}")
                ap("")
        # Shape-Key-Animationen & -Driver (Action/Driver haengen am Key-Block)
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

            def _kb_parse(_p):
                if _p.startswith('key_blocks["'):
                    _eq = _p.find('"]', 12)
                    if _eq > 12:
                        return _p[12:_eq], _p[_eq + 2:].lstrip(".")
                return None, None

            _act = self.actions.get(_kact_name) if _kact_name else None
            if _act and _act.get("fcurves"):
                ap(f"# Shape-Key-Animation von '{_mname}': Action '{_kact_name}'")
                for _fc in _act["fcurves"]:
                    _kbname, _attr = _kb_parse(_fc["rna_path"])
                    if _kbname is None or not _attr:
                        ap(f"#   (Pfad '{_fc['rna_path']}' nicht als Shape-Key aufloesbar)")
                        continue
                    ap(f"_kb = {_ov}.data.shape_keys.key_blocks[{_kbname!r}]")
                    _scalar = _attr in ("value", "mute", "slider_min", "slider_max")
                    for _k in _fc["keys"]:
                        if _scalar:
                            ap(f"_kb.{_attr} = {fnum(_k['value'])}")
                            ap(f"_kb.keyframe_insert(data_path={_attr!r}, "
                               f"frame={fnum(_k['frame'])})")
                        else:
                            ap(f"_kb.{_attr}[{_fc['array_index']}] = {fnum(_k['value'])}")
                            ap(f"_kb.keyframe_insert(data_path={_attr!r}, "
                               f"index={_fc['array_index']}, frame={fnum(_k['frame'])})")
                    ap("")
            for _drv in _kdrvs:
                _kbname, _attr = _kb_parse(_drv["rna_path"])
                if _kbname is None or not _attr:
                    continue
                ap(f"# Shape-Key-Driver von '{_mname}': {_drv['rna_path']}")
                ap(f"_kb = {_ov}.data.shape_keys.key_blocks[{_kbname!r}]")
                _didx = (-1 if _attr in ("value", "mute", "slider_min",
                                         "slider_max")
                         else _drv["array_index"])
                ap(f"_drv = _kb.driver_add({_attr!r}, {_didx})")
                ap(f"_drv.driver.type = {DRIVER_TYPE_MAP.get(_drv['type_int'], 'SCRIPTED')!r}")
                if _drv.get("expression"):
                    ap(f"_drv.driver.expression = {_drv['expression']!r}")
                for _var in _drv.get("variables", []):
                    ap("_var = _drv.driver.variables.new()")
                    ap(f"_var.name = {_var['name']!r}")
                    ap(f"_var.type = {DRIVER_VAR_TYPE_MAP.get(_var['type_int'], 'SINGLE_PROP')!r}")
                    for _ti, _t in enumerate(_var.get("targets", [])):
                        if _t.get("id_name") and _t["id_name"] in self._obj_vars:
                            ap(f"_var.targets[{_ti}].id = {self._obj_vars[_t['id_name']]}")
                        if _t.get("data_path"):
                            ap(f"_var.targets[{_ti}].data_path = {_t['data_path']!r}")
                ap("")
        # Aktionen ohne Objekt-Zuweisung als Kommentar-Referenz
        assigned = {i.get("action_name") for i in self.objects_info}
        assigned |= {m.get("key_action") for m in self.meshes.values()}
        for aname, act in self.actions.items():
            if aname not in assigned and act.get("fcurves"):
                ap(f"# Action '{aname}' (keinem Objekt zugeordnet):")
                for fc in act["fcurves"]:
                    ap(f"#   {fc['rna_path']}[{fc['array_index']}]: " +
                       ", ".join(f"F{fnum(k['frame'])}={fnum(k['value'])}"
                                 for k in fc["keys"][:20]) +
                       (" ..." if len(fc["keys"]) > 20 else ""))

    def _keyframe_target_code(self, ov, path, idx, val):
        # Einfache Pfade: location / rotation_euler / scale / delta_* / rotation_quaternion
        simple = {"location", "rotation_euler", "rotation_quaternion",
                  "rotation_axis_angle", "scale", "delta_location",
                  "delta_rotation_euler", "delta_rotation_quaternion",
                  "delta_scale"}
        if path in simple:
            return f"{ov}.{path}[{idx}] = {fnum(val)}"
        if path.startswith('["') and path.endswith('"]'):
            return f"{ov}{path} = {py_repr(val)}"
        if path.startswith("pose.bones["):
            # pose.bones["Name"].location etc.
            return f"{ov}.{path}[{idx}] = {fnum(val)}"
        return None

    # -- Textbloecke -------------------------------------------------------------------
    def _gen_texts(self, L):
        if not self.texts:
            return
        ap = L.append
        ap("# --- Eingebettete Textbloecke / Skripte aus der .blend ---")
        for ti, (name, info) in enumerate(self.texts.items()):
            content = info["content"]
            ap(f"# Textblock: {name} ({len(content)} Zeichen)")
            ap(f"_text_{ti} = bpy.data.texts.new(name={name!r})")
            if '"""' not in content and "\\" not in content[-3:]:
                ap(f'_text_{ti}.write("""')
                for line in content.split("\n"):
                    ap(line)
                ap('""")')
            else:
                ap(f"_text_{ti}.write({content!r})")
            ap("")

    # -- Szene / Welt ---------------------------------------------------------------------
    def _gen_scene_world(self, L):
        ap = L.append
        ap("# --- Szene / Welt ---")
        for sc in self.scenes_info:
            ap(f"# Szene '{sc['name']}': Engine={sc['engine']!r} "
               f"Frames {sc['frame_start']}-{sc['frame_end']} "
               f"Aufloesung {sc['res_x']}x{sc['res_y']} FPS {sc['fps']}")
            ap(f"bpy.context.scene.frame_start = {sc['frame_start']}")
            ap(f"bpy.context.scene.frame_end = {sc['frame_end']}")
            ap(f"bpy.context.scene.frame_current = {sc['frame_current']}")
            ap(f"bpy.context.scene.render.resolution_x = {sc['res_x']}")
            ap(f"bpy.context.scene.render.resolution_y = {sc['res_y']}")
            if sc["fps"]:
                ap(f"bpy.context.scene.render.fps = {sc['fps']}")
            if sc.get("fps_base") not in (None, 1.0):
                ap(f"bpy.context.scene.render.fps_base = {fnum(sc['fps_base'])}")
            if sc["engine"]:
                ap("try:")
                ap(f"    bpy.context.scene.render.engine = {sc['engine']!r}")
                ap("except Exception:")
                ap(f"    pass  # Render-Engine {sc['engine']!r} gibt es in dieser Blender-Version nicht")
            if sc.get("camera") and sc["camera"] in getattr(self, "_obj_vars", {}):
                ap(f"bpy.context.scene.camera = {self._obj_vars[sc['camera']]}")
            ap("")
        if self.world_info:
            nodes = self.world_info["nodetree"].get("nodes", [])
            ap(f"# Welt '{self.world_info['name']}'")
            ap("_world = bpy.data.worlds.new(name="
               f"{self.world_info['name']!r})")
            ap("bpy.context.scene.world = _world")
            if nodes:
                self._gen_node_tree(L, self.world_info["nodetree"],
                                    "_world", "world")
            ap("")

    # -- Drahtmodell-Vorschau (SVG) -------------------------------------------------------

    def preview_svg(self, max_polys=900, mesh_name=None):
        """Schattierte isometrische Vorschau des groessten Meshes als SVG.
        Liefert (svg|None, meshname, vertices, polys)."""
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
        # Painter-Sortierung: Kamera in (+x,+y,+z)-Richtung, ferne
        # Flaechen haben die kleinere Summe -> aufsteigend zeichnen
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
        """Lokaler Mirror-Modifier fuer die Vorschau (Achsen aus flag).

        Spiegelt die Geometrie an den lokalen Ursprungsebenen;
        Bisect/Clip/Merge werden ignoriert (Vorschau-Naeherung).
        Mit Mirror-Objekt wird nicht gespiegelt."""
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
        """Preview-relevante Modifier in Stack-Reihenfolge anwenden
        (Mirror, Array, Subdivision - alles Naeherungen, nur fuer die
        Vorschau; der generierte Code enthaelt die echten Modifier)."""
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
                return verts, polys, pmats  # Fit-to-Object: nicht in Preview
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
        """Lineare Unterteilung (Mittelpunkte) fuer die Vorschau."""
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
        """Voxel-Clustering fuer die Vorschau.

        Statt jeden n-ten Face-Index zu nehmen (grosse Meshes wirken dann
        wie eine Punktwolke, kleine Meshes verlieren fast alle Flaechen),
        werden Vertices in Voxel-Zellen verschmolzen und die Polygone auf
        die Cluster-Zentren neu aufgebaut - die Oberflaeche bleibt
        geschlossen. Liefert (verts, polys, pmats); polys/pmats bleiben
        gleich lang.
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
        # Dual-Flaechen: pro Voxel-Repraesentant eine Flaeche aus den
        # Cluster-Zentren seiner Nachbar-Vertices (nach Winkel um die
        # Vertex-Normale sortiert). Reine Remap-Flaechen wuerden bei
        # dichten Quad-Grids (Terrain) fast alle zu Punkten/Linien
        # degenerieren und Loecher hinterlassen; die Dual-Flaechen
        # ueberdecken die Oberflaeche dagegen lueckenlos.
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
            _done = False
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
                    _done = _emit(_ids, _faces_r[0])
            # nicht abgedeckte Reps faengt das Remap unten ab
        # Remapped Original-Flaechen: dicht bei Dreiecks-Meshes (Kronen),
        # duenn bei Quad-Grids - dort tragen die Dual-Flaechen oben.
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
        """Geometrie fuer den interaktiven Viewer (JSON).

        Liefert {'verts': [[x,y,z],...], 'polys': [[i,...],...], 'name': ...}
        oder None. Reduktion per Voxel-Clustering (_preview_downsample),
        damit das Mesh geschlossen bleibt statt als Punktwolke.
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
        # Whole-scene preview geometry: all mesh objects with world
        # transforms. Budget wird pro Mesh nach Wurzel-Polygonzahl mit
        # Mindestanteil verteilt und per Voxel-Clustering reduziert -
        # kleine Meshes (Hauswaende, Fenster...) bleiben so sichtbar,
        # statt bei einem globalen Face-Stride auf 1 Face zu schrumpfen.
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
        # Animierte Teilszene fuer die Browser-Vorschau: lokale Geometrien
        # der animierten Mesh-Objekte (inkl. ihrer Nachkommen, die von der
        # Bewegung der Eltern mitgezogen werden) plus pro Frame
        # abgetastete Weltmatrizen. Nicht-animierte Objekte liefert die
        # statische scene_preview; die UI blendet die hier enthaltenen
        # Objekte dort per face_obj aus. Shape Keys/Drivers bleiben
        # unberuecksichtigt (Transformations-Animation genuegt fuer die
        # Vorschau).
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
                # Keine Szenen-Info (Analyze-Pfad): Range aus den
                # tatsaechlichen Keyframe-Zeiten der animierten Kanaele.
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

    # -- Statistik ----------------------------------------------------------------------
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
    # Kommentar-sicher: keine Umbrueche
    return s.replace("\n", " ")


def analyze_blend(data, filename="datei.blend"):
    """Leichte Inhalts-Erkennung einer .blend (ohne Geometrie-Dekodierung):
    Version, Objekt-/Mesh-/Material-Zahlen, Vertex-/Polygon-Summen,
    Bilder (inkl. eingebetteter/packed Groessen), Animation vorhanden?
    Dient der UI, um Optionen sinnvoll vorzukonfigurieren."""
    exp = BlendExporter(data, filename=filename, options={})
    exp.open()
    try:
        bf = exp.bf
        tn = bf.index.type_names
        structs = bf.index.structures
        counts = {}
        totvert = 0
        totpoly = 0
        _mesh_cands = []
        images = []
        has_anim = False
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
                    pass
            elif t == "Image":
                try:
                    im = bf._from_address(h.addr)
                    nm = cstr(safe_get(safe_get(im, "id"), "name"))
                    pf = safe_get(im, "packedfile")
                    psz = 0
                    if pf is not None:
                        try:
                            psz = int_val(safe_get(pf, "size"))
                        except Exception:
                            psz = 0
                    images.append({"name": nm, "packed": pf is not None,
                                   "size": psz})
                except Exception:
                    pass
            elif t == "Object" and not has_anim:
                try:
                    adt = bf._from_address(h.addr)
                    if ptr_of(adt, "adt"):
                        has_anim = True
                except Exception:
                    pass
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
                    pass
                if _cum_v >= _env_int("BLEND2CODE_ANALYZE_MAX_VERTS", 1500000):
                    break
            # Materialien extrahieren (Farbinfo fuer die Vorschau)
            try:
                for _h2, _o2 in bf.blocks:
                    if tn[structs[_h2.sdna][0]] != "Material":
                        continue
                    try:
                        exp.extract_material(bf._from_address(_h2.addr))
                    except Exception:
                        pass
            except Exception:
                pass
            # Actions lesen (Animations-Vorschau)
            try:
                for _h3, _o3 in bf.blocks:
                    if tn[structs[_h3.sdna][0]] != "bAction":
                        continue
                    try:
                        exp.extract_action(bf._from_address(_h3.addr))
                    except Exception:
                        pass
            except Exception:
                pass
            # Minimal object infos first, so previews use world transforms
            try:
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
                        pass
            except Exception:
                pass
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
                _scene = None
            try:
                _scene_anim = exp._scene_anim_geom()
            except Exception:
                _scene_anim = None
        except Exception:
            pass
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


def export_blend_to_code(data, filename="datei.blend", options=None, progress=None):
    """Main entry: bytes -> (code, stats)"""
    _opts = dict(options or {})
    try:
        _mb = int(_opts.get("max_output_mb", 25) or 0)
    except Exception:
        _mb = 25
    _limit_bytes = int(_mb * 1000000 * 0.98) if _mb > 0 else None
    _attempts = [0]

    def _emit(pct, label):
        if progress is not None:
            try:
                if pct >= 100:
                    progress(100, label)
                elif _attempts[0] > 1:
                    progress(60 + int(pct) * 35 // 100, label)
                else:
                    progress(pct, label)
            except Exception:
                pass

    code = ""
    exp = None
    _nbytes = 0
    _dropped = []
    _prev_nbytes = 0
    while True:
        _attempts[0] += 1
        exp = BlendExporter(data, filename=filename, options=dict(_opts))
        if progress is not None:
            exp._progress_cb = _emit
        _emit(3, "Reading file")
        exp.extract_all()
        code = exp.generate_code()
        _nbytes = len(code.encode("utf-8", "surrogatepass"))
        if _limit_bytes and _nbytes > _limit_bytes and _attempts[0] < 8:
            _acted = False
            _cur_t = int(_opts.get("target_verts", 0) or 0)
            _geo_weak = False
            if _cur_t and _prev_nbytes > _limit_bytes:
                _prev_over = _prev_nbytes - _limit_bytes
                _geo_weak = (_prev_nbytes - _nbytes) < 0.35 * _prev_over
            if exp.total_verts > 0 and not _geo_weak:
                _new_target = int(_limit_bytes * 0.99 * exp.total_verts / _nbytes)
                _new_target = max(1000, _new_target)
                if _cur_t and _new_target >= _cur_t:
                    _new_target = max(1000, _cur_t // 2)
                if not _cur_t or _new_target < _cur_t:
                    _opts["target_verts"] = _new_target
                    _acted = True
            if not _acted:
                for _key, _lbl in (("embed_images", "embedded images"),
                                   ("include_animation", "animation"),
                                   ("include_nodes", "shader nodes"),
                                   ("include_texts", "text blocks")):
                    if _opts.get(_key, True):
                        _opts[_key] = False
                        _dropped.append(_lbl)
                        _opts.pop("target_verts", None)
                        _acted = True
                        break
            if _acted:
                _prev_nbytes = _nbytes
                continue
        break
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
        _wtxt = (f"Output limited to {_mb} MB: re-exported with target "
                 f"{int(_opts.get('target_verts', 0) or 0)} vertices")
        if _dropped:
            _wtxt += f"; dropped to fit: {', '.join(_dropped)}"
        _wtxt += f" (final size {_nbytes} bytes)."
        if _limit_bytes and _nbytes > _limit_bytes:
            _wtxt += " NOTE: output still above the limit - try mode 'Kompakt' or a smaller target."
        st["warnings"] = [_wtxt] + st["warnings"]
    _emit(100, "Done")
    return code, st


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def _main(argv):
    args = argv[1:]
    out_path = None
    kompakt = False
    rekonstruktiv = False
    ohne_uvs = False
    ohne_bilder = False
    ohne_kommentare = False
    ohne_auto_reduce = False
    save_blend = False
    target_verts = 0
    weld = False
    info_only = False
    max_output_mb = 25
    jobs = None
    files = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-o", "--out") and i + 1 < len(args):
            out_path = args[i + 1]
            i += 2
        elif a == "--kompakt":
            kompakt = True
            i += 1
        elif a == "--rekonstruktiv":
            rekonstruktiv = True
            i += 1
        elif a == "--ohne-uvs":
            ohne_uvs = True
            i += 1
        elif a == "--ohne-bilder":
            ohne_bilder = True
            i += 1
        elif a == "--ohne-kommentare":
            ohne_kommentare = True
            i += 1
        elif a == "--ohne-auto-reduce":
            ohne_auto_reduce = True
            i += 1
        elif a == "--save-blend":
            save_blend = True
            i += 1
        elif a == "--weld":
            weld = True
            i += 1
        elif a == "--target-verts" and i + 1 < len(args):
            try:
                target_verts = int(args[i + 1])
            except ValueError:
                target_verts = 0
            i += 2
        elif a == "--max-output-mb" and i + 1 < len(args):
            try:
                max_output_mb = int(args[i + 1])
            except ValueError:
                max_output_mb = 25
            i += 2
        elif a == "--jobs" and i + 1 < len(args):
            try:
                jobs = int(args[i + 1])
            except ValueError:
                jobs = 0
            i += 2
        elif a == "--info":
            info_only = True
            i += 1
        elif a in ("-v", "--version"):
            print("Blend -> Code 22.12.2026 (v1.6.0, with Blender 5.3 support)")
            return 0
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            files.append(a)
            i += 1
    if not files:
        print("Usage: python3 main.py FILE.blend [-o out.py] "
              "[--kompakt] [--rekonstruktiv] [--ohne-kommentare] "
              "[--ohne-auto-reduce] [--save-blend] [--max-output-mb N]", file=sys.stderr)
        return 2
    path = files[0]
    try:
        data = open(path, "rb").read()
    except OSError as e:
        print(f"ERROR: cannot read '{path}': {e.strerror or e}", file=sys.stderr)
        return 1
    if info_only:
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
    opts = {"max_verts": 6000, "kompakt": True} if kompakt else {}
    if rekonstruktiv:
        opts["rekonstruktiv"] = True
    if ohne_uvs:
        opts["include_uvs"] = False
    if ohne_bilder:
        opts["embed_images"] = False
    if ohne_kommentare:
        opts["comments"] = False
    if ohne_auto_reduce:
        opts["auto_reduce"] = False
    if save_blend:
        opts["save_blend"] = True
    if target_verts >= 1000:
        opts["target_verts"] = target_verts
    if weld:
        opts["weld"] = True
    opts["max_output_mb"] = max_output_mb
    if jobs is not None:
        opts["jobs"] = jobs if jobs > 0 else "off"
    try:
        code, st = export_blend_to_code(data, filename=os.path.basename(path),
                                        options=opts)
    except BlendExportError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if out_path:
        open(out_path, "w", encoding="utf-8").write(code)
        print(f"Code written to {out_path} "
              f"({st['code_chars']} chars, {st['objects']} objects)",
              file=sys.stderr)
    else:
        sys.stdout.write(code)
    for w in st.get("warnings", []):
        print(f"# Warning: {w}", file=sys.stderr)
    return 0





# ======================================================================

# Eingebettete Web-Oberflaeche (index.html)

# ======================================================================

INDEX_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Blend → Code — convert .blend to bpy code (build 22.12.2026, with Blender 5.3 support)</title>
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
  // ---- Animations-Vorschau (Whole scene mit animierten Objekten) ----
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
  // ---- Interaktiver 3D-Viewer (Canvas: drehen / zoomen / schwenken) ----
  var VIEW0_EL = 0.61548;  // ~35.26 Grad (isometrische Startansicht wie im SVG)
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
    faces.sort(function(a,b){ return b.dep - a.dep; });  // ferne Flaechen zuerst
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
    """System-Check: Hardware-Info + Converter-Timings (CPU-lastig).

    Liefert (textreport, timings-dict). Die GPU wird vom Converter
    nicht genutzt (reines CPU/Python); sie wird nur gemeldet.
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


# Webserver (Teil der All-in-one-Datei)
# ======================================================================
import webbrowser as _webbrowser
import threading
import urllib.parse as _urlparse
from http.server import BaseHTTPRequestHandler as _BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer

def _env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except Exception:
        return default


_SINGLE_MAX_UPLOAD = max(1024 * 1024, _env_int("BLEND2CODE_MAX_INPUT_MB", 1024) * 1024 * 1024)
_SINGLE_LOCK = threading.Lock()
_JOBS = {}
_JOBS_LOCK = threading.Lock()
_JOB_SEQ = [0]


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
        _job_update(job_id, state="error",
                    error=f"Unexpected error while reading the file: {e}")
_SINGLE_MODES = {"alles": 100000000, "mittel": 25000, "kompakt": 6000, "rekonstruktiv": 100000000}


class _SingleHandler(_BaseHTTPRequestHandler):
    server_version = "BlendToCode/1.0"
    protocol_version = "HTTP/1.1"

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
        if path == "/api/benchmark":
            try:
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
        parsed = _urlparse.urlparse(self.path)
        if parsed.path.rstrip("/") == "/api/check":
            try:
                _ln = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                _ln = 0
            _raw = self.rfile.read(_ln) if _ln > 0 else b""
            try:
                _code = _raw.decode("utf-8")
                compile(_code, "<code>", "exec")
                self._send_json(200, {"ok": True})
            except SyntaxError as e:
                self._send_json(200, {"ok": False,
                                       "error": f"Syntax error in line {e.lineno}: {e.msg}"})
            except Exception as e:
                self._send_json(200, {"ok": False, "error": str(e)})
            return
        if parsed.path.rstrip("/") == "/api/analyze":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > _SINGLE_MAX_UPLOAD:
                self._send_json(413, {"error": f"File too large (max. {_SINGLE_MAX_UPLOAD // (1024 * 1024)} MB)."})
                return
            if length <= 0:
                self._send_json(400, {"error": "No file received. Please select a .blend file."})
                return
            _ba = bytearray()
            _rest = length
            while _rest > 0:
                _chunk = self.rfile.read(min(1024 * 1024, _rest))
                if not _chunk:
                    break
                _ba += _chunk
                _rest -= len(_chunk)
            _fname_raw = self.headers.get("X-Filename") or "datei.blend"
            try:
                _fname = _urlparse.unquote(_fname_raw)
            except Exception:
                _fname = "datei.blend"
            try:
                with _SINGLE_LOCK:
                    _res = analyze_blend(bytes(_ba), filename=_fname)
                self._send_json(200, _res)
            except BlendExportError as e:
                self._send_json(400, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": f"Analysis failed: {e}"})
            return
        if parsed.path.rstrip("/") not in ("/api/parse", "/api/convert"):
            self._send_json(404, {"error": "Unknown endpoint."})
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
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > _SINGLE_MAX_UPLOAD:
            self._send_json(413, {"error": f"File too large (max. {_SINGLE_MAX_UPLOAD // (1024 * 1024)} MB)."})
            return
        if length <= 0:
            self._send_json(400, {"error": "No file received. Please select a .blend file."})
            return
        _ba = bytearray()
        _rest = length
        while _rest > 0:
            _chunk = self.rfile.read(min(1024 * 1024, _rest))
            if not _chunk:
                break
            _ba += _chunk
            _rest -= len(_chunk)
        data = bytes(_ba)
        fname_raw = self.headers.get("X-Filename") or "datei.blend"
        try:
            filename = _urlparse.unquote(fname_raw)
        except Exception:
            filename = "datei.blend"
        if not filename.lower().endswith(".blend"):
            filename += ".blend"
        if parsed.path.rstrip("/") == "/api/convert":
            with _JOBS_LOCK:
                _JOB_SEQ[0] += 1
                _jid = "job%d" % _JOB_SEQ[0]
                if len(_JOBS) > 24:
                    _done_ids = [_k for _k, _v in list(_JOBS.items())
                                 if _v.get("state") != "running"]
                    for _k in _done_ids[:len(_JOBS) - 24]:
                        _JOBS.pop(_k, None)
                _JOBS[_jid] = {"state": "running", "progress": 1,
                                "stage": "Uploading"}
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


def _ensure_zstandard():
    """Optional-Paket 'zstandard' bei Bedarf automatisch installieren.

    Der Converter laeuft auch ohne (Pure-Python-Decoder); das Modul
    beschleunigt nur die Dekompression moderner .blend-Dateien.
    Abschaltbar mit BLEND2CODE_NO_AUTOINSTALL=1. Rueckgabe True, wenn
    das Modul (nach evtl. Installation) importierbar ist."""
    try:
        import zstandard  # noqa: F401
        return True
    except Exception:
        pass
    if os.environ.get("BLEND2CODE_NO_AUTOINSTALL", "").lower() in ("1", "true", "yes"):
        print("zstandard: not installed (auto-install disabled) - using built-in decoder.", flush=True)
        return False
    print("zstandard not found - installing automatically (one-time, ~1 MB)...", flush=True)
    _r = None
    try:
        import subprocess as _sp
        _r = _sp.run([sys.executable, "-m", "pip", "install", "--quiet", "zstandard"],
                     timeout=180, capture_output=True, text=True)
    except Exception as e:
        print("zstandard auto-install failed (%s) - continuing with built-in decoder." % e, flush=True)
        return False
    try:
        import zstandard
        print("zstandard installed (%s)." % getattr(zstandard, "__version__", "?"), flush=True)
        return True
    except Exception:
        print("zstandard auto-install did not take effect - continuing with built-in decoder.", flush=True)
        if _r is not None and _r.returncode != 0 and _r.stderr:
            _tail = _r.stderr.strip().splitlines()
            if _tail:
                print("pip: " + _tail[-1][:200], flush=True)
        return False


def _single_serve(port=8000, open_browser=True):
    _ensure_zstandard()
    srv = None
    last_err = None
    chosen = port
    for cand in range(port, port + 21):
        try:
            srv = _ThreadingHTTPServer(("0.0.0.0", cand), _SingleHandler)
            chosen = cand
            break
        except OSError as e:
            last_err = e
            continue
    if srv is None:
        raise last_err
    url = f"http://127.0.0.1:{chosen}/"
    print("Blend -> Code is running: " + url, flush=True)
    print("Blend -> Code 22.12.2026 (v1.6.0, with Blender 5.3 support)", flush=True)
    print("Upload a .blend in the browser, copy the code, paste it into a chat.")
    print("(Press Ctrl+C to stop)")
    if open_browser:
        def _open():
            try:
                _webbrowser.open(url)
            except Exception:
                pass
        threading.Timer(1.0, _open).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nGestoppt.")
    return 0


def _standalone_main(argv):
    args = list(argv[1:])
    # CLI-Modus: erste Datei ist eine .blend (oder -h/--help)
    if args and (args[0].lower().endswith(".blend") or args[0] in ("-h", "--help", "-v", "--version")
                 or any(a.lower().endswith(".blend") for a in args)):
        return _main(argv)
    if "--benchmark" in args:
        _txt, _data = _run_benchmark()
        _bi = args.index("--benchmark")
        _out = args[_bi + 1] if _bi + 1 < len(args) and not args[_bi + 1].startswith("-") else None
        if _out:
            with open(_out, "w", encoding="utf-8") as _fh:
                _fh.write(_txt)
            print(f"Benchmark report written to {_out}")
        else:
            print(_txt, end="" if _txt.endswith("\n") else "\n")
        return 0
    port = 8000
    open_browser = True
    for a in args:
        if a in ("--no-browser", "--no-open"):
            open_browser = False
        elif a in ("--browser", "--open"):
            open_browser = True
        else:
            try:
                port = int(a)
            except ValueError:
                pass
    if os.environ.get("PORT"):
        try:
            port = int(os.environ["PORT"])
        except ValueError:
            pass
    return _single_serve(port=port, open_browser=open_browser)


if __name__ == "__main__":
    raise SystemExit(_standalone_main(sys.argv))
