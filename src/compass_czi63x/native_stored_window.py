"""Bounded read-only stored-array window from one independently verified full member."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed
from .native_member_array import NativeMemberArrayView, MAX_MEMBER_BYTES
from .native_plane_collection_view import NativeCollectionHeaderRequest, NativeCollectionHeaderView
from .native_stored_pixel import _pixel_position, check

@dataclass(frozen=True)
class NativeStoredWindowRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version","header_request","member_index","stored_x","stored_y",
            "width","height","max_member_bytes","max_window_bytes"})
        check(value["schema_version"]=="native-stored-window-request/1",
            "Нужен явный запрос окна сохранённого массива.",status=400)
        NativeCollectionHeaderRequest.from_dict(value["header_request"])
        for key,minimum in (("member_index",0),("stored_x",0),("stored_y",0),("width",1),("height",1)):
            check(type(value[key]) is int and minimum<=value[key]<=2**63-1,
                "Нужны точные целые origin/size; нет округления, clipping или пустого default.",
                code="NATIVE_STORED_WINDOW_OPTIONS_INVALID",status=400)
        for key in ("max_member_bytes","max_window_bytes"):
            check(type(value[key]) is int and 1<=value[key]<=MAX_MEMBER_BYTES,
                "Нужны явные пределы исходного member и окна.",
                code="NATIVE_STORED_WINDOW_CAPACITY_INVALID",status=400)
        text=canonical(value)
        check(len(text.encode())<=65536,"Полный запрос окна превышает предел.",
            code="COMMAND_TOO_LARGE",status=413)
        return cls(text)

    def to_dict(self):
        return json.loads(self.data_json)

    def _bound(self,header):
        request=type(self).from_dict(self.to_dict())
        o=request.to_dict()
        check(type(header) is NativeCollectionHeaderView,"Нужен независимый полный header.")
        anchor=NativeCollectionHeaderRequest.from_dict(o["header_request"])
        checked=NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(anchor)
        members=checked.to_dict()["report"]["members"]
        check(o["member_index"]<len(members),"Member вне независимой коллекции.",
            code="NATIVE_STORED_WINDOW_MEMBER_NOT_FOUND",status=416)
        storage=members[o["member_index"]]["storage"]
        check(storage["size_bytes"]<=o["max_member_bytes"],"Полный member превышает явный предел.",
            code="NATIVE_STORED_WINDOW_MEMBER_LIMIT",status=413)
        # The shared position validator requires literal uint16 C order and singleton non-XY axes.
        _pixel_position(storage,o["stored_x"],o["stored_y"])
        axes,shape=storage["axes"],storage["shape"]
        check(o["stored_x"]+o["width"]<=shape[axes.index("X")]
            and o["stored_y"]+o["height"]<=shape[axes.index("Y")],
            "Окно выходит за сохранённую плоскость; clipping запрещён.",
            code="NATIVE_STORED_WINDOW_RANGE_INVALID",status=416)
        count=2*o["width"]*o["height"]
        check(count<=o["max_window_bytes"],"Окно превышает явный byte budget.",
            code="NATIVE_STORED_WINDOW_LIMIT",status=413)
        return request,checked,storage

@dataclass(frozen=True)
class NativeStoredWindowView:
    request_json: str
    header_json: str
    member_view: NativeMemberArrayView

    @classmethod
    def from_member(cls,*,request,header,member_view):
        check(type(request) is NativeStoredWindowRequest and type(member_view) is NativeMemberArrayView,
            "Нужны независимый запрос и проверенный полный immutable member.")
        request,header,_=request._bound(header)
        o=request.to_dict()
        member=member_view.validated()
        check(member.request_json==canonical(o["header_request"])
            and member.header_json==header.data_json and member.member_index==o["member_index"]
            and member.max_member_bytes==o["max_member_bytes"],
            "Полный member отличается от независимого window context/capacity.",
            code="NATIVE_STORED_WINDOW_CONTEXT_CHANGED")
        return cls(request.data_json,header.data_json,member)

    def validated(self):
        return type(self).from_member(
            request=NativeStoredWindowRequest.from_dict(json.loads(self.request_json)),
            header=NativeCollectionHeaderView.from_dict(json.loads(self.header_json)),
            member_view=self.member_view)

    def _array(self):
        o=json.loads(self.request_json)
        # Preserve EVERY native returned axis and dtype; this is only basic slicing.
        raw=self.member_view.array()
        storage=json.loads(self.header_json)["report"]["members"][o["member_index"]]["storage"]
        slices=tuple(slice(o["stored_x"],o["stored_x"]+o["width"]) if axis=="X"
            else slice(o["stored_y"],o["stored_y"]+o["height"]) if axis=="Y"
            else slice(None) for axis in storage["axes"])
        window=raw[slices]
        expected=[o["width"] if axis=="X" else o["height"] if axis=="Y" else n
            for axis,n in zip(storage["axes"],storage["shape"])]
        check(not window.flags.writeable and window.dtype.str==storage["dtype"]
            and list(window.shape)==expected and window.nbytes==2*o["width"]*o["height"],
            "Окно изменило literal bytes/dtype/axes/shape.")
        return window

    def array(self):
        return self.validated()._array()

    def metadata(self):
        checked=self.validated()
        o=json.loads(checked.request_json)
        metadata=checked.member_view.metadata()
        window=checked._array()
        # One bounded packed byte copy is only for the window digest, no interpolation/cast.
        packed=window.tobytes(order="C")
        check(len(packed)<=o["max_window_bytes"],"Окно превышает byte budget.",
            code="NATIVE_STORED_WINDOW_LIMIT",status=413)
        return metadata | dict(
            schema_version="native-stored-window-view/1",
            window_request_sha256=sha256(checked.request_json.encode()).hexdigest(),
            stored_origin={"X":o["stored_x"],"Y":o["stored_y"]},
            stored_extent={"X":o["width"],"Y":o["height"]},
            stored_end_exclusive={"X":o["stored_x"]+o["width"],"Y":o["stored_y"]+o["height"]},
            window_axes=metadata["storage"]["axes"],window_shape=list(window.shape),
            window_dtype=window.dtype.str,window_strides_bytes=list(window.strides),
            window_bytes=window.nbytes,window_packed_sha256=sha256(packed).hexdigest(),
            max_window_bytes=o["max_window_bytes"],
            coordinate_system="STORED_ARRAY_ZERO_BASED_INDEX_NOT_FILE_OR_PHYSICAL",
            raw_representation="BOUNDED_BASIC_SLICE_OF_EXACT_NATIVE_MEMBER_NO_CAST_OR_TRANSPOSE",
            window_packing="C_ORDER_IN_UNCHANGED_RETURNED_AXES",
            physical_coordinates=None,physical_coordinates_reason="STORED_INDEX_IS_NOT_A_PHYSICAL_TRANSFORM",
            scientific_measurement="NOT_QUALIFIED",metadata_dictionary_additions="NONE_IMAGE_WINDOW_ONLY")

    @classmethod
    def from_metadata(cls,value,*,request,header,member_view):
        checked=cls.from_member(request=request,header=header,member_view=member_view)
        expected=checked.metadata()
        closed(value,set(expected))
        check(canonical(value)==canonical(expected),
            "Window metadata отличается от исходного запроса/header/member.",
            code="NATIVE_STORED_WINDOW_METADATA_CHANGED")
        return checked
